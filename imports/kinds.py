"""What can be batch imported, column by column, and how each row is saved.

Each kind is one sheet of the template (or one CSV file). Columns are matched by name, ignoring
case, spaces and punctuation, against the column's key, its label and a list of names other
platforms use for the same thing ("Company", "Account name", "Customer" all mean the name).

Every row is saved through the normal models, so the same rules apply as when someone types it
into the portal: SMPP limits, IP lists, unique names, portal isolation.
"""
import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

from django.core.exceptions import ValidationError
from django.db.models import Q

from core.models import Country, Currency, NumberType, PaymentTerms, TimeOfDay, portal_default_currency
from crm.models import Account, Address, ClientSmsc, Contact, HttpEndpoint, SmppUser, Smsc
from inventory import services as num_services
from inventory.models import BillingGroup, BillingGroupRate, Number
from wholesale.models import BuyRate, Network, RouteEntry, RoutePlan, SellRate, VendorBind


class RowError(Exception):
    """A row can't be imported. The message is shown to the person as it is."""


@dataclass
class Col:
    key: str
    label: str
    help: str
    required: bool = False
    aliases: tuple = ()
    example: str = ""
    choices: tuple = ()  # allowed words, shown as a dropdown in the template


@dataclass
class Kind:
    key: str
    sheet: str           # sheet name in the template
    label: str           # what it is, in a sentence
    cols: list
    aliases: tuple = ()  # other sheet names that mean this
    apply: object = None
    finish: object = None
    match: dict = field(default_factory=dict)

    def col(self, key):
        return next(c for c in self.cols if c.key == key)


def norm(s):
    return re.sub(r"[^a-z0-9]", "", str(s or "").lower())


YES = {"yes", "y", "true", "1", "on", "enabled", "enable", "active", "x", "ticked"}
NO = {"no", "n", "false", "0", "off", "disabled", "disable", "inactive", ""}


def yes_no(v, default, what):
    s = str(v or "").strip().lower()
    if s == "":
        return default
    if s in YES:
        return True
    if s in NO:
        return False
    raise RowError(f"{what}: “{v}” should be Yes or No.")


SIGNS = re.compile(r"[\s£$€¥₹]")
CODED = re.compile(r"^(?:[A-Za-z]{3})?(-?[\d.,]+)(?:[A-Za-z]{3})?$")  # 0.005, GBP0.005, 0.005 GBP


def money(v, what, required=False):
    s = SIGNS.sub("", str(v or "").strip())
    m = CODED.match(s)
    if s and not m:
        raise RowError(f"{what}: “{v}” isn't a number. Enter a price such as 0.005.")
    s = m.group(1) if m else s
    if not s:
        if required:
            raise RowError(f"{what} is empty. Enter a price such as 0.005.")
        return None
    if "," in s and "." not in s:
        s = s.replace(",", ".")  # 0,005 written the European way
    s = s.replace(",", "")
    try:
        d = Decimal(s)
    except InvalidOperation:
        raise RowError(f"{what}: “{v}” isn't a number. Enter a price such as 0.005.")
    if d < 0:
        raise RowError(f"{what} can't be below zero.")
    if d.as_tuple().exponent < -5:
        raise RowError(f"{what}: “{v}” has more than 5 decimal places, which is the most the switch keeps.")
    return d


def whole(v, what, default):
    s = str(v or "").strip()
    if not s:
        return default
    try:
        return int(Decimal(s))
    except InvalidOperation:
        raise RowError(f"{what}: “{v}” should be a whole number.")


def pick(v, options, what, default=None):
    """options: {canonical: [words that mean it]}."""
    s = norm(v)
    if not s:
        if default is None:
            raise RowError(f"{what} is empty. Use one of: {', '.join(options)}.")
        return default
    for key, words in options.items():
        if s in {norm(w) for w in words} | {norm(key)}:
            return key
    raise RowError(f"{what}: “{v}” isn't one we understand. Use one of: {', '.join(options)}.")


def clean_messages(e: ValidationError, labels):
    out = []
    for name, errs in e.message_dict.items():
        label = labels.get(name, "" if name == "__all__" else name.replace("_", " "))
        if len(errs) > 1:  # our own SMPP-limit message says it better than Django's length one
            errs = [m for m in errs if not m.startswith("Ensure this value has at most")] or errs
        for msg in errs:
            out.append(f"{label}: {msg}" if label else msg)
    return " ".join(out)


def full_clean(obj, labels, exclude=None):
    try:
        obj.full_clean(exclude=exclude)
    except ValidationError as e:
        raise RowError(clean_messages(e, labels))


# ---------- lookups (cached per import run) ----------

class Lookups:
    def __init__(self):
        self.accounts = {}
        self.groups = {}

    def account(self, name, what="Company", need=None):
        n = str(name or "").strip()
        if not n:
            raise RowError(f"{what} is empty. Give the company name exactly as on the Suppliers and clients sheet.")
        key = n.casefold()
        if key not in self.accounts:
            self.accounts[key] = Account.objects.filter(title__iexact=n).first()
        acc = self.accounts[key]
        if not acc:
            raise RowError(f"No supplier or client called “{n}”. Add it on the Suppliers and clients sheet, "
                           "or check the spelling.")
        if need == "supplier" and not acc.is_supplier:
            raise RowError(f"“{acc}” isn't marked as a supplier. Set its Type to Supplier or Both.")
        if need == "client" and not acc.is_client:
            raise RowError(f"“{acc}” isn't marked as a client. Set its Type to Client or Both.")
        return acc

    def forget_account(self, name):
        self.accounts.pop(str(name).strip().casefold(), None)


def find_country(v):
    s = str(v or "").strip()
    if not s:
        return None
    return (Country.objects.filter(Q(name__iexact=s) | Q(iso2__iexact=s)).first()
            or Country.objects.filter(dial_code=s.lstrip("+").lstrip("0")).first())


def need_country(v, what="Country"):
    c = find_country(v)
    if not c:
        if not str(v or "").strip():
            raise RowError(f"{what} is empty. Use the name (United Kingdom), the 2-letter code (GB) or the dialling code (44).")
        raise RowError(f"{what}: “{v}” isn't a country we know. Use the name (United Kingdom), the 2-letter code "
                       "(GB) or the dialling code (44).")
    return c


def find_currency(v, default=None):
    s = str(v or "").strip().upper()
    if not s:
        return default
    c = Currency.objects.filter(code=s).first() or Currency.objects.filter(symbol=s).first()
    if not c:
        raise RowError(f"Currency “{v}” isn't one we know. Use the 3-letter code, e.g. GBP, USD or EUR.")
    return c


def find_terms(v, default=None):
    s = str(v or "").strip()
    if not s:
        return default
    t = PaymentTerms.objects.filter(title__iexact=s).first()
    if not t:
        names = ", ".join(PaymentTerms.objects.values_list("title", flat=True)[:12])
        raise RowError(f"Payment terms “{v}” aren't set up. Use one of: {names}.")
    return t


def all_times():
    return TimeOfDay.objects.filter(title="All Times").first()


# ---------- 1. Suppliers and clients ----------

TYPES = {"Supplier": ["supplier", "vendor", "provider", "carrier", "operator", "inbound", "supplier only"],
         "Client": ["client", "customer", "buyer", "client only"],
         "Both": ["both", "supplier and client", "supplier & client", "client and supplier", "supplier/client"]}


def apply_account(ctx, r):
    name = str(r.get("name") or "").strip()
    if not name:
        raise RowError("Company name is empty.")
    kind = pick(r.get("type"), TYPES, "Type")
    acc = Account.objects.filter(title__iexact=name).first()
    if acc and not ctx.update:
        return "kept", acc
    status = "updated" if acc else "new"
    acc = acc or Account(title=name, currency=portal_default_currency())
    acc.is_supplier = acc.is_supplier or kind in ("Supplier", "Both")
    acc.is_client = acc.is_client or kind in ("Client", "Both")
    acc.currency = find_currency(r.get("currency"), acc.currency or portal_default_currency())
    acc.payment_terms = find_terms(r.get("payment_terms"), acc.payment_terms)
    for f in ("billing_email", "tags", "notes"):
        if str(r.get(f) or "").strip():
            setattr(acc, f, str(r[f]).strip())
    tz = str(r.get("billing_time_zone") or "").strip()
    if tz:
        from zoneinfo import available_timezones
        zones = {z.casefold(): z for z in available_timezones()} | {"utc": "UTC", "gmt": "UTC"}
        if tz.casefold() not in zones:
            raise RowError(f"Billing time zone “{tz}” isn't one we know. Use a name like UTC, Europe/London "
                           "or America/New_York.")
        acc.billing_time_zone = zones[tz.casefold()]
    vat = money(r.get("vat_rate"), "VAT %")
    if vat is not None:
        acc.vat_rate = vat
    full_clean(acc, {"title": "Company name", "billing_email": "Billing email"}, exclude=["account_manager"])
    acc.save()
    ctx.lookups.forget_account(name)
    contact = str(r.get("contact_name") or "").strip()
    email, phone = str(r.get("contact_email") or "").strip(), str(r.get("contact_phone") or "").strip()
    if (contact or email or phone) and not (email and acc.contacts.filter(email__iexact=email).exists()):
        first, _, last = (contact or email.split("@")[0] or "Contact").partition(" ")
        c = Contact(account=acc, first_name=first[:60], surname=last[:60], email=email, telephone=phone[:40])
        full_clean(c, {"email": "Contact email"}, exclude=["account"])
        c.save()
    address = str(r.get("address") or "").strip()
    if address and not acc.addresses.filter(address1__iexact=address[:120]).exists():
        Address(account=acc, address1=address[:120], postcode=str(r.get("postcode") or "").strip()[:20],
                country=find_country(r.get("country"))).save()
    return status, acc


ACCOUNTS = Kind(
    "accounts", "Suppliers and clients",
    "Companies you deal with. Suppliers send traffic to your numbers; clients receive it from you.",
    [Col("name", "Company name", "The company name, exactly as you want it on invoices. Other sheets point to "
         "the company by this name.", True,
         ("company", "account", "account name", "customer", "customer name", "client name", "supplier name",
          "title", "name", "company name", "organisation", "organization", "business name"), "Acme Telecom Ltd"),
     Col("type", "Type", "Supplier (sends us traffic and pays us), Client (we pass traffic to them and pay "
         "them) or Both.", True, ("account type", "role", "kind", "relationship", "category"), "Supplier",
         tuple(TYPES)),
     Col("currency", "Currency", "3-letter code their rates and invoices are in, e.g. GBP. Blank = your "
         "portal's currency.", False, ("ccy", "currency code", "billing currency"), "GBP"),
     Col("payment_terms", "Payment terms", "How often they're invoiced and when they pay, e.g. 30/45. Must "
         "match terms set up on the switch.", False, ("terms", "billing terms", "payment term", "invoice terms"),
         "30/45"),
     Col("billing_email", "Billing email", "Where invoices and statements go. Several addresses: separate "
         "with commas.", False, ("invoice email", "accounts email", "finance email", "billing"),
         "accounts@acme.example"),
     Col("contact_name", "Contact name", "Optional. The main person to talk to.", False,
         ("contact", "contact person", "full name", "person"), "Sam Lee"),
     Col("contact_email", "Contact email", "Optional. Their email address.", False,
         ("email", "e-mail", "email address", "contact e-mail"), "sam@acme.example"),
     Col("contact_phone", "Contact phone", "Optional. Their phone number.", False,
         ("phone", "telephone", "mobile", "tel", "phone number"), "+44 20 7946 0000"),
     Col("address", "Address", "Optional. First line of their address.", False,
         ("address1", "street", "address line 1"), "1 High Street"),
     Col("postcode", "Postcode", "Optional.", False, ("zip", "zip code", "postal code"), "EC1A 1AA"),
     Col("country", "Country", "Optional. Where the company is based.", False, ("company country",), "United Kingdom"),
     Col("billing_time_zone", "Billing time zone", "Optional. When their billing days start and end, e.g. UTC "
         "or Europe/London. Blank = UTC.", False, ("time zone", "timezone", "tz"), "UTC"),
     Col("vat_rate", "VAT %", "Optional. VAT added to their invoices. Blank = your portal's rate. 0 = none.",
         False, ("vat", "tax", "tax rate", "vat rate"), "20"),
     Col("tags", "Tags", "Optional labels for your own use, e.g. UK, priority.", False, ("labels", "group"), ""),
     Col("notes", "Notes", "Optional private notes. Customers never see these.", False,
         ("note", "comments", "comment", "remarks"), "")],
    aliases=("accounts", "customers", "companies", "suppliers", "clients", "crm"), apply=apply_account)


# ---------- 2. SMPP logins (they connect to us) ----------

ROLES = {"Sends us SMS": ["supplier", "sends", "send", "sends us sms", "submit", "transmitter", "inbound"],
         "Receives SMS from us": ["client", "receives", "receive", "receives sms from us", "deliver", "receiver"],
         "Outbound SMS supplier": ["wholesale", "outbound", "a2p", "outbound sms supplier", "outbound sms customer",
                                   "mt", "customer"]}
ROLE_VALUE = {"Sends us SMS": SmppUser.SUPPLIER, "Receives SMS from us": SmppUser.CLIENT,
              "Outbound SMS supplier": SmppUser.WHOLESALE}


def apply_smpp_login(ctx, r):
    from core.tenancy import current_id
    acc = ctx.lookups.account(r.get("account"))
    username = str(r.get("username") or "").strip()
    if not username:
        raise RowError("Login name is empty.")
    if not str(r.get("role") or "").strip():
        if acc.is_supplier and not acc.is_client:
            role = SmppUser.SUPPLIER
        elif acc.is_client and not acc.is_supplier:
            role = SmppUser.CLIENT
        else:
            raise RowError(f"“{acc}” is both a supplier and a client, so say what this login is for in "
                           "the What it's for column.")
    else:
        role = ROLE_VALUE[pick(r.get("role"), ROLES, "What it's for")]
    if SmppUser.unscoped.filter(username=username).exclude(tenant_id=current_id()).exists():
        raise RowError(f"Login name “{username}” is already used by another company on this switch. Login "
                       "names must be unique across the whole switch: pick another and give it to them.")
    su = SmppUser.objects.filter(username=username).first()
    if su and su.account_id != acc.pk:
        raise RowError(f"Login name “{username}” already belongs to {su.account} in your portal.")
    if su and not ctx.update:
        return "kept", su
    status = "updated" if su else "new"
    su = su or SmppUser(account=acc, username=username)
    su.role = role
    su.title = str(r.get("title") or "").strip() or su.title or username
    if str(r.get("password") or "").strip():
        su.password = str(r["password"]).strip()
    elif not su.pk:
        raise RowError("Password is empty. SMPP logins need one, up to 8 characters.")
    su.ip = str(r.get("ip") or "").strip() or su.ip
    su.system_type = str(r.get("system_type") or "").strip() or su.system_type
    su.enabled = ctx.enabled(r.get("enabled"), su.enabled if su.pk else True)
    full_clean(su, {"username": "Login name", "password": "Password", "ip": "Allowed IPs",
                    "system_type": "System type", "title": "Name"}, exclude=["account"])
    su.save()
    if role == SmppUser.WHOLESALE:
        ctx.make_customer(acc)
    return status, su


SMPP_LOGINS = Kind(
    "smpp_logins", "SMPP logins to us",
    "Logins other companies use to connect to your switch over SMPP.",
    [Col("account", "Company", "The company this login belongs to, as named on the Suppliers and clients sheet.",
         True, ("customer", "client", "supplier", "account name", "company name", "owner", "name"), "Acme Telecom Ltd"),
     Col("username", "Login name", "The SMPP system_id they connect with. Up to 16 characters. Must be unique "
         "on the whole switch.", True, ("system id", "systemid", "system_id", "smpp username", "user", "login",
                                        "user name", "esme", "smpp user"), "acme01"),
     Col("password", "Password", "Their SMPP password. 8 characters at most.", True,
         ("pass", "pwd", "smpp password", "secret"), "s3cr3t!"),
     Col("role", "What it's for", "Sends us SMS (a supplier's login), Receives SMS from us (a client's login) "
         "or Outbound SMS supplier (sends us outbound SMS to route on). Blank = worked out from the company's type.", False,
         ("role", "type", "direction", "purpose", "bind type"), "Sends us SMS", tuple(ROLES)),
     Col("title", "Name", "Optional. A short name for the login. Blank = the login name.", False,
         ("label", "description", "bind name", "connection name"), "Acme main"),
     Col("ip", "Allowed IPs", "Optional. Only accept connections from these IP addresses, comma separated. "
         "Blank = any.", False, ("ip", "ips", "ip address", "source ip", "whitelist", "allowed ip", "ip whitelist"),
         "203.0.113.10"),
     Col("system_type", "System type", "Optional. Leave blank unless they gave you one.", False,
         ("systemtype", "system_type"), ""),
     Col("enabled", "On", "Optional. Yes or No. Only used if you choose to keep each connection's on/off "
         "setting from the file.", False, ("enabled", "active", "status"), "Yes")],
    aliases=("smpp users", "smpp accounts", "esme", "smpp logins", "binds to us", "logins"), apply=apply_smpp_login)


# ---------- 3. Connections we make (we bind to them) ----------

USES = {"Numbers (they send us SMS)": ["smsc", "numbers", "inbound", "supplier", "receive"],
        "Outbound SMS (client)": ["outbound sms (vendor)", "vendor", "outbound", "route", "termination", "send",
                                  "wholesale", "a2p"],
        "Client SMSC (we send them their SMS)": ["client smsc", "client", "clientsmsc", "push to client",
                                                 "deliver to client", "client server"]}


def apply_connection(ctx, r):
    acc = ctx.lookups.account(r.get("account"))
    host = str(r.get("host") or "").strip()
    if not host:
        raise RowError("Host / IP is empty. Give the address we connect to.")
    if ":" in host and host.count(":") == 1 and not str(r.get("port") or "").strip():
        host, port_s = host.split(":")
        r = {**r, "port": port_s}
    use = pick(r.get("use"), USES, "Used for", default="Numbers (they send us SMS)")
    port = whole(r.get("port"), "Port", 2775)
    title = str(r.get("title") or "").strip() or f"{acc} {host}:{port}"[:80]
    model = Smsc if use.startswith("Numbers") else ClientSmsc if use.startswith("Client") else VendorBind
    if model is ClientSmsc and not acc.is_client:
        raise RowError(f"“{acc}” isn't marked as a client. Set its Type to Client or Both.")
    obj = model.objects.filter(account=acc, title__iexact=title).first()
    if obj and not ctx.update:
        return "kept", obj
    status = "updated" if obj else "new"
    obj = obj or model(account=acc, title=title)
    if model is Smsc:
        obj.ip = host
        obj.transceiver = pick(r.get("bind_mode"), BIND_MODES, "Connection type", "Transceiver") == "Transceiver"
    elif model is ClientSmsc:
        obj.host = host
        obj.transceiver = pick(r.get("bind_mode"), BIND_MODES, "Connection type", "Transceiver") == "Transceiver"
        obj.tps = whole(r.get("tps"), "Max messages per second", obj.tps or 10)
    else:
        obj.host = host
        obj.bind_mode = (VendorBind.TRX if pick(r.get("bind_mode"), BIND_MODES, "Connection type", "Transceiver")
                         == "Transceiver" else VendorBind.TX_RX)
        obj.tps = whole(r.get("tps"), "Max messages per second", obj.tps or 10)
    obj.port = port
    obj.username = str(r.get("username") or "").strip() or obj.username
    if str(r.get("password") or "").strip():
        obj.password = str(r["password"]).strip()
    obj.system_type = str(r.get("system_type") or "").strip() or obj.system_type
    obj.enabled = ctx.enabled(r.get("enabled"), obj.enabled if obj.pk else True)
    if not obj.username:
        raise RowError("Login name is empty. Give the system_id they gave you.")
    if not obj.password:
        raise RowError("Password is empty. Give the password they gave you, 8 characters at most.")
    full_clean(obj, {"username": "Login name", "password": "Password", "ip": "Host / IP", "host": "Host / IP",
                     "port": "Port", "system_type": "System type", "title": "Name", "tps": "Max messages per second"},
               exclude=["account"])
    obj.save()
    if model is VendorBind:
        ctx.make_vendor(acc)
    return status, obj


BIND_MODES = {"Transceiver": ["trx", "transceiver", "one connection", "tx/rx", "both"],
              "Transmitter + receiver": ["tx_rx", "transmitter + receiver", "two connections", "separate",
                                         "transmitter and receiver"]}

CONNECTIONS = Kind(
    "connections", "Connections we make",
    "SMPP connections your switch makes out to someone else's server, with the login they gave you.",
    [Col("account", "Company", "The company we connect to, as named on the Suppliers and clients sheet.", True,
         ("customer", "supplier", "vendor", "carrier", "account name", "company name", "name"), "Big Carrier plc"),
     Col("host", "Host / IP", "Their server address, e.g. 198.51.100.7 or smpp.carrier.example.", True,
         ("ip", "ip address", "host", "hostname", "server", "address", "smsc ip", "smsc host", "remote ip"),
         "198.51.100.7"),
     Col("port", "Port", "Their SMPP port. Blank = 2775.", False, ("smpp port", "remote port"), "2775"),
     Col("username", "Login name", "The system_id they gave you. Up to 16 characters.", True,
         ("system id", "systemid", "system_id", "user", "login", "user name", "smpp username"), "ourlogin"),
     Col("password", "Password", "The password they gave you. 8 characters at most.", True,
         ("pass", "pwd", "smpp password", "secret"), "p4ssw0rd"),
     Col("use", "Used for", "Numbers (they send SMS to your numbers over it), Outbound SMS (client: you "
         "send outbound SMS from your suppliers over it) or Client SMSC (a client's own server: you send them the SMS for "
         "their numbers over it). Blank = Numbers.", False,
         ("type", "purpose", "direction", "connection type", "role"), "Numbers (they send us SMS)", tuple(USES)),
     Col("title", "Name", "Optional. A short name for the connection. Blank = company and host.", False,
         ("label", "description", "bind name", "connection name", "smsc name"), "Big Carrier UK"),
     Col("bind_mode", "Connection type", "Optional. Transceiver (one connection, most common) or Transmitter "
         "+ receiver (two). Blank = Transceiver.", False, ("bind mode", "bind type", "mode", "transceiver"),
         "Transceiver", tuple(BIND_MODES)),
     Col("system_type", "System type", "Optional. Leave blank unless they gave you one.", False,
         ("systemtype",), ""),
     Col("tps", "Max messages per second", "Optional, outbound SMS clients and client SMSCs only. Blank = 10.", False,
         ("tps", "throughput", "speed", "rate limit", "mps"), "10"),
     Col("enabled", "On", "Optional. Yes or No. Only used if you choose to keep each connection's on/off "
         "setting from the file.", False, ("enabled", "active", "status"), "Yes")],
    aliases=("smsc", "smscs", "binds", "vendor binds", "connections", "outbound binds", "routes"),
    apply=apply_connection)


# ---------- 4. Web addresses we push SMS to ----------

def apply_endpoint(ctx, r):
    acc = ctx.lookups.account(r.get("account"), need="client")
    url = str(r.get("url") or "").strip()
    if not url:
        raise RowError("Web address is empty.")
    title = str(r.get("title") or "").strip() or url.split("//")[-1].split("/")[0][:80]
    obj = HttpEndpoint.objects.filter(account=acc, title__iexact=title).first()
    if obj and not ctx.update:
        return "kept", obj
    status = "updated" if obj else "new"
    obj = obj or HttpEndpoint(account=acc, title=title)
    obj.url = url
    obj.method = pick(r.get("method"), {"POST": ["post"], "GET": ["get"]}, "Method", "POST")
    for f in ("to_param", "from_param", "message_param"):
        if str(r.get(f) or "").strip():
            setattr(obj, f, str(r[f]).strip())
    obj.enabled = ctx.enabled(r.get("enabled"), obj.enabled if obj.pk else True)
    full_clean(obj, {"url": "Web address", "title": "Name"}, exclude=["account"])
    obj.save()
    return status, obj


ENDPOINTS = Kind(
    "endpoints", "Web addresses for SMS",
    "For clients who take their SMS over HTTP: the web address we send each message to.",
    [Col("account", "Company", "The client, as named on the Suppliers and clients sheet.", True,
         ("client", "customer", "account name", "company name", "name"), "Acme Telecom Ltd"),
     Col("url", "Web address", "The full address we call for each SMS, starting https://.", True,
         ("url", "endpoint", "callback", "callback url", "http url", "webhook", "push url"),
         "https://sms.acme.example/inbound"),
     Col("method", "Method", "Optional. POST or GET. Blank = POST.", False, ("http method", "verb"), "POST",
         ("POST", "GET")),
     Col("title", "Name", "Optional. A short name. Blank = the web site's name.", False,
         ("label", "description"), "Acme inbound"),
     Col("to_param", "Recipient field", "Optional. The field name their system expects for the number the SMS "
         "was sent to. Blank = to.", False, ("to field", "to parameter", "destination field"), "to"),
     Col("from_param", "Sender field", "Optional. The field name for who sent it. Blank = from.", False,
         ("from field", "from parameter", "sender parameter"), "from"),
     Col("message_param", "Message field", "Optional. The field name for the text. Blank = message.", False,
         ("text field", "message parameter", "text parameter", "body field"), "message"),
     Col("enabled", "On", "Optional. Yes or No. Only used if you choose to keep each connection's on/off "
         "setting from the file.", False, ("enabled", "active", "status"), "Yes")],
    aliases=("http endpoints", "endpoints", "http", "webhooks", "sms http", "urls"), apply=apply_endpoint)


# ---------- 5. Billing groups ----------

USED_FOR = {"SMS": ["sms", "text"], "Voice": ["voice", "calls", "call"],
            "SMS & voice": ["both", "sms & voice", "sms and voice", "sms/voice", "voice & sms", "all"]}
USED_FOR_VALUE = {"SMS": BillingGroup.SMS, "Voice": BillingGroup.VOICE, "SMS & voice": BillingGroup.BOTH}


def apply_group(ctx, r):
    sup = ctx.lookups.account(r.get("supplier"), "Supplier", need="supplier")
    title = str(r.get("title") or "").strip()
    if not title:
        raise RowError("Billing group name is empty.")
    g = BillingGroup.objects.filter(supplier=sup, title__iexact=title).first()
    if g and not ctx.update:
        ctx.lookups.groups.pop(title.casefold(), None)
        return "kept", g
    status = "updated" if g else "new"
    g = g or BillingGroup(supplier=sup, title=title)
    g.routing_type = USED_FOR_VALUE[pick(r.get("routing_type"), USED_FOR, "Used for", "SMS")]
    g.country = need_country(r.get("country")) if (r.get("country") or not g.pk) else g.country
    g.currency = find_currency(r.get("currency"), g.currency if g.pk else (sup.currency or portal_default_currency()))
    nt = str(r.get("number_type") or "").strip()
    if nt:
        g.number_type = NumberType.objects.filter(title__iexact=nt).first()
        if not g.number_type:
            names = ", ".join(NumberType.objects.values_list("title", flat=True))
            raise RowError(f"Number type “{nt}” isn't set up. Use one of: {names}, or leave it blank.")
    if str(r.get("network") or "").strip():
        g.network = str(r["network"]).strip()[:60]
    terms = find_terms(r.get("payment_terms"), sup.payment_terms or
                       PaymentTerms.objects.filter(title="30/45").first() or PaymentTerms.objects.first())
    if not terms:
        raise RowError("Payment terms are empty. Give terms such as 30/45.")
    rate_in = money(r.get("rate_in"), "Rate in", required=True)
    rate_out = money(r.get("rate_out"), "Rate out") or Decimal(0)
    v_in = money(r.get("voice_rate_in"), "Voice rate in")
    v_out = money(r.get("voice_rate_out"), "Voice rate out")
    full_clean(g, {"title": "Billing group name", "country": "Country", "currency": "Currency"},
               exclude=["supplier", "number_type"])
    g.save()
    tod = all_times()
    for ch in g.channels:
        if ch == "voice" and g.routing_type == BillingGroup.BOTH:
            i, o = (v_in if v_in is not None else rate_in), (v_out if v_out is not None else rate_out)
        else:
            i, o = rate_in, rate_out
        BillingGroupRate.objects.update_or_create(
            billing_group=g, channel=ch, slot=1, time_of_day=tod,
            defaults={"payment_terms": terms, "rate_in": i, "rate_out": o})
    ctx.lookups.groups.pop(title.casefold(), None)
    return status, g


GROUPS = Kind(
    "billing_groups", "Billing groups",
    "Number ranges you hold from a supplier: the country, and the rates in and out.",
    [Col("supplier", "Supplier", "The supplier the numbers come from, as named on the Suppliers and clients "
         "sheet.", True, ("vendor", "carrier", "provider", "account", "company", "supplier name"), "Big Carrier plc"),
     Col("title", "Billing group name", "A name for the range, e.g. UK Mobile 1. The Numbers sheet points to "
         "it by this name.", True, ("name", "group", "group name", "range", "range name", "billing group",
                                    "product", "tariff"), "UK Mobile 1"),
     Col("country", "Country", "Where the numbers are. Name, 2-letter code or dialling code.", True,
         ("country name", "destination", "iso", "country code"), "United Kingdom"),
     Col("rate_in", "Rate in", "What the supplier pays you per SMS (or per minute for voice).", True,
         ("rate", "price", "buy", "buy rate", "cost", "payout in", "supplier rate", "rate in"), "0.005"),
     Col("rate_out", "Rate out", "Your usual payout to a client per SMS (or minute). You can set a different "
         "one per client on the Numbers sheet. Blank = 0.", False,
         ("sell", "sell rate", "client rate", "payout", "payout out", "rate out"), "0.003"),
     Col("routing_type", "Used for", "SMS, Voice or SMS & voice. Blank = SMS.", False,
         ("routing type", "service", "channel", "traffic type", "type"), "SMS", tuple(USED_FOR)),
     Col("currency", "Currency", "3-letter code the rates are in. Blank = the supplier's currency.", False,
         ("ccy",), "GBP"),
     Col("payment_terms", "Payment terms", "Terms these rates apply to, e.g. 30/45. Blank = the supplier's "
         "terms.", False, ("terms",), "30/45"),
     Col("number_type", "Number type", "Optional, e.g. Mobile or Geographic. Must be a type set up on the "
         "switch.", False, ("type of number", "numbering type", "number kind"), "Mobile"),
     Col("network", "Network", "Optional. The mobile network, e.g. Vodafone.", False,
         ("operator", "mno", "network name"), "Vodafone"),
     Col("voice_rate_in", "Voice rate in", "Only for SMS & voice groups: the per-minute rate in. Blank = the "
         "same as Rate in.", False, ("voice in", "voice rate", "minute rate in"), ""),
     Col("voice_rate_out", "Voice rate out", "Only for SMS & voice groups: the per-minute payout. Blank = the "
         "same as Rate out.", False, ("voice out", "minute rate out"), "")],
    aliases=("groups", "billing groups", "ranges", "number ranges", "products", "tariffs"), apply=apply_group)


# ---------- 6. Numbers (and who they're given to) ----------

SCI = re.compile(r"^\s*\d+(\.\d+)?[eE]\+?\d+\s*$")


def apply_number(ctx, r):
    raw = str(r.get("number") or "").strip()
    if not raw:
        raise RowError("Number is empty.")
    if SCI.match(raw):
        raise RowError(f"“{raw}” looks like Excel scientific notation, so the real digits are lost. Format the "
                       "number column as Text in Excel, save, and upload again.")
    gname = str(r.get("billing_group") or "").strip()
    if not gname:
        raise RowError("Billing group is empty. Every number needs the range it belongs to.")
    sname = str(r.get("supplier") or "").strip()
    key = (gname.casefold(), sname.casefold())
    if key not in ctx.lookups.groups:
        qs = BillingGroup.objects.filter(title__iexact=gname).select_related("country", "supplier")
        if sname:
            qs = qs.filter(supplier__title__iexact=sname)
        found = list(qs[:2])
        ctx.lookups.groups[key] = found
    found = ctx.lookups.groups[key]
    if not found:
        raise RowError(f"No billing group called “{gname}”{' for ' + sname if sname else ''}. Add it on the "
                       "Billing groups sheet, or check the spelling.")
    if len(found) > 1:
        raise RowError(f"More than one supplier has a billing group called “{gname}”. Fill in the Supplier "
                       "column to say which.")
    group = found[0]
    n = num_services.normalise(raw)
    n = num_services.to_international([n], group.country.dial_code or "")[0]
    if not 6 <= len(n) <= 15:
        raise RowError(f"“{raw}” isn't a phone number. Numbers need 6 to 15 digits, with the country code.")
    if n in ctx.numbers_seen:
        raise RowError(f"+{n} is in the file twice. Only the first one is used.")
    ctx.numbers_seen.add(n)
    client = None
    if str(r.get("client") or "").strip():
        client = ctx.lookups.account(r.get("client"), "Client", need="client")
    rate = money(r.get("client_rate"), "Client rate")
    if rate is not None and not client:
        raise RowError("Client rate is filled in but Client is empty. Give the client the number goes to.")
    ctx.pending_numbers.append((ctx.row_ref, n, group, client, rate))
    return "pending", None


def finish_numbers(ctx):
    """Numbers are saved together at the end: one query per few thousand, not one per row."""
    from core.tenancy import current_id
    rows = ctx.pending_numbers
    if not rows:
        return
    wanted = [n for _, n, _, _, _ in rows]
    elsewhere = set()
    mine = {}
    for i in range(0, len(wanted), 5000):
        chunk = wanted[i:i + 5000]
        for num, tid in Number.unscoped.filter(number__in=chunk).values_list("number", "tenant_id"):
            if tid != current_id():
                elsewhere.add(num)
        mine.update({x.number: x for x in Number.objects.filter(number__in=chunk).select_related("billing_group")})
    to_add, allocs = {}, {}
    for ref, n, group, client, rate in rows:
        if n in elsewhere:
            ctx.problem(ref, f"+{n} is already on this switch under another company. A number can only be in "
                             "one portal; ask the platform admin if it should move to you.")
            continue
        existing = mine.get(n)
        if existing and not ctx.update:
            ctx.count(ref, "kept")
            continue
        if existing and existing.billing_group_id != group.pk:
            Number.objects.filter(pk=existing.pk).update(billing_group=group)
            existing.billing_group = group
        if not existing:
            to_add.setdefault(group.pk, (group, []))[1].append(n)
        ctx.count(ref, "updated" if existing else "new")
        if client:
            allocs.setdefault((client.pk, rate, group.pk), (client, rate, group, []))[3].append(n)
    for group, nums in to_add.values():
        # Same rule as the Numbers page. Import still adds them (the file is the person's decision), but says so.
        bad = num_services.number_mismatches(group, nums)
        if bad.other_country:
            ctx.notes.append(f"Check: {len(bad.other_country):,} numbers in “{group.title}” don't start with "
                             f"+{group.country.dial_code} ({group.country.name}), e.g. +{bad.other_country[0]}.")
        if bad.outside_prefixes:
            ctx.notes.append(f"Check: {len(bad.outside_prefixes):,} numbers in “{group.title}” don't start with "
                             f"{group.supplier}'s number prefixes, e.g. +{bad.outside_prefixes[0]}.")
        num_services.add_numbers(group, nums, user=ctx.user, via="import")
    for client, rate, group, nums in allocs.values():
        terms_row = group.rates.order_by("slot").first()
        terms = terms_row.payment_terms if terms_row else None
        rates = None
        if rate is not None:
            rates = [dict(slot=1, payment_terms=terms, time_of_day=all_times(), rate_out=rate)]
        objs = list(Number.objects.filter(number__in=nums).select_related("billing_group"))
        num_services.allocate(objs, client, payment_terms=terms, rates=rates, user=ctx.user, via="import")
        ctx.allocated += len(objs)


NUMBERS = Kind(
    "numbers", "Numbers",
    "Your phone numbers, the billing group each belongs to, and optionally the client it's given to.",
    [Col("number", "Number", "The phone number with its country code, e.g. 447700900123. Spaces, + and a "
         "leading 0 (local format) are fine. In Excel, format this column as Text.", True,
         ("msisdn", "did", "phone", "phone number", "telephone number", "e164", "tn", "cli", "dnis", "numbers",
          "virtual number", "long number", "lvn"), "447700900123"),
     Col("billing_group", "Billing group", "The range it belongs to, as named on the Billing groups sheet.", True,
         ("group", "billing group name", "range", "range name", "product", "tariff", "plan"), "UK Mobile 1"),
     Col("supplier", "Supplier", "Optional. Only needed if two suppliers have a billing group with the same "
         "name.", False, ("vendor", "carrier", "provider"), ""),
     Col("client", "Client", "Optional. The client this number is given to (allocated), as named on the "
         "Suppliers and clients sheet. Blank = not given to anyone yet.", False,
         ("customer", "allocated to", "assigned to", "account", "client name", "customer name", "allocation"),
         "Acme Telecom Ltd"),
     Col("client_rate", "Client rate", "Optional. What you pay that client per SMS (or minute) for this "
         "number. Blank = the billing group's Rate out.", False,
         ("rate out", "payout", "client payout", "sell rate", "rate", "price"), "0.003")],
    aliases=("numbers", "dids", "msisdns", "inventory", "allocations", "number list"),
    apply=apply_number, finish=finish_numbers)


# ---------- 7. Outbound SMS prices ----------

PRICE_TYPES = {"Sell (supplier pays us)": ["sell", "sell (customer pays us)", "customer", "sale", "selling", "price"],
               "Buy (we pay the client)": ["buy", "buy (we pay the vendor)", "vendor", "cost", "purchase"]}


def find_network(v, country):
    """A network on the shared list by MCC-MNC (234-15) or by name within the country. Blank = None."""
    raw_net = str(v or "").strip()
    if not raw_net:
        return None
    m = re.match(r"^\s*(\d{3})\s*[-/ ]?\s*(\d{2,3})\s*$", raw_net)
    if m:
        net = (Network.objects.filter(mcc=m.group(1), mnc=m.group(2)).first()
               or Network.objects.filter(mcc=m.group(1), mnc=m.group(2).zfill(2)).first())
    else:
        net = Network.objects.filter(country=country, name__iexact=raw_net).first() if country else None
    if not net:
        raise RowError(f"Network “{raw_net}” isn't on the shared network list. Use its MCC-MNC, e.g. 234-15, "
                       "or leave Network blank for the whole country.")
    if country and net.country_id != country.pk:
        raise RowError(f"Network “{raw_net}” is in {net.country}, not {country}.")
    return net


def apply_rate(ctx, r):
    acc = ctx.lookups.account(r.get("account"))
    kind = pick(r.get("kind"), PRICE_TYPES, "Sell or buy")
    model = SellRate if kind.startswith("Sell") else BuyRate
    country = need_country(r.get("country"))
    net = None
    net = find_network(r.get("network"), country)
    rate = money(r.get("rate"), "Price", required=True)
    obj = model.objects.filter(account=acc, country=country, network=net).first()
    if obj and not ctx.update:
        return "kept", obj
    status = "updated" if obj else "new"
    obj = obj or model(account=acc, country=country, network=net)
    obj.rate = rate
    obj.save()
    (ctx.make_customer if model is SellRate else ctx.make_vendor)(acc)
    return status, obj


RATES = Kind(
    "rates", "Outbound SMS prices",
    "Prices per message for outbound SMS: what each supplier pays you and what each client charges you.",
    [Col("account", "Company", "The supplier or client, as named on the Suppliers and clients sheet.", True,
         ("customer", "vendor", "client", "supplier", "account name", "company name", "name"), "Acme Telecom Ltd"),
     Col("kind", "Sell or buy", "Sell (the supplier pays you this) or Buy (you pay the client this).", True,
         ("type", "rate type", "price type", "direction", "sell/buy"), "Sell (supplier pays us)", tuple(PRICE_TYPES)),
     Col("country", "Country", "Name, 2-letter code or dialling code.", True,
         ("destination", "country name", "iso", "country code", "mcc country"), "United Kingdom"),
     Col("network", "Network", "Optional. The network's MCC-MNC, e.g. 234-15. Blank = every network in the "
         "country.", False, ("mccmnc", "mcc-mnc", "mcc mnc", "operator", "network name", "mnc"), ""),
     Col("rate", "Price", "Price per message, in the company's currency.", True,
         ("rate", "price", "cost", "sell rate", "buy rate", "amount", "per sms"), "0.025")],
    aliases=("rates", "prices", "rate card", "ratecard", "sell rates", "buy rates", "price list", "pricing"),
    apply=apply_rate)


# ---------- 8. Route plans ----------

MODES = {"Least cost": ["lcr", "least cost", "cheapest", "cheapest first", "least cost routing"],
         "Priority order": ["priority", "priority order", "order", "fixed", "manual"],
         "Best delivery rate": ["quality", "best delivery", "best delivery rate", "delivery", "dlr"],
         "Split by percentage": ["split", "split by percentage", "percentage", "percent", "share", "load balance"]}
MODE_KEYS = {"Least cost": RoutePlan.LCR, "Priority order": RoutePlan.PRIORITY,
             "Best delivery rate": RoutePlan.QUALITY, "Split by percentage": RoutePlan.SPLIT}


def apply_route(ctx, r):
    title = str(r.get("plan") or "").strip()
    if not title:
        raise RowError("Route plan is empty. Give the plan's name, e.g. Premium.")
    if len(title) > 60:
        raise RowError("Route plan: the name can be at most 60 characters.")
    plan = RoutePlan.objects.filter(title__iexact=title).first()
    plan_is_new = plan is None
    if plan_is_new or ctx.update:
        plan = plan or RoutePlan(title=title)
        if str(r.get("mode") or "").strip() or plan_is_new:
            plan.mode = MODE_KEYS[pick(r.get("mode"), MODES, "How clients are picked", "Least cost")]
        skip = str(r.get("min_delivery_pct") or "").strip()
        if skip:
            pct = whole(skip, "Skip clients delivering under (%)", None)
            if not 0 < pct <= 100:
                raise RowError("Skip clients delivering under (%) is a whole number from 1 to 100.")
            plan.min_delivery_pct = pct
        full_clean(plan, {"title": "Route plan"}, exclude=["notes"])
        plan.save()
    acc = ctx.lookups.account(r.get("client"), "Client", need="client")
    country = need_country(r.get("country")) if str(r.get("country") or "").strip() else None
    net = find_network(r.get("network"), country)
    if net and not country:
        country = net.country
    priority = whole(r.get("priority"), "Priority", 1)
    if not 0 < priority < 1000:
        raise RowError("Priority is a whole number from 1 (tried first) to 999.")
    share = whole(r.get("share"), "Share (%)", None)
    if share is not None and not 0 < share <= 100:
        raise RowError("Share (%) is a whole number from 1 to 100, or blank for failover only.")
    entry = RouteEntry.objects.filter(plan=plan, country=country, network=net, vendor=acc).first()
    if entry and not ctx.update:
        return "kept", entry
    status = "updated" if entry else "new"
    ctx.make_vendor(acc)
    entry = entry or RouteEntry(plan=plan, country=country, network=net, vendor=acc)
    entry.priority, entry.share = priority, share
    entry.save()
    return status, entry


ROUTES = Kind(
    "route_plans", "Route plans",
    "How outbound SMS picks a client: one row for each client allowed for a destination in a plan.",
    [Col("plan", "Route plan", "The plan's name, e.g. Premium. Rows with the same name make one plan; a new name "
         "makes a new plan.", True, ("plan name", "route plan name", "routing plan", "plan", "route"), "Premium"),
     Col("mode", "How clients are picked", "Least cost (cheapest first), Priority order (the order you give), Best "
         "delivery rate, or Split by percentage. Blank = Least cost for a new plan.", False,
         ("mode", "routing mode", "routing type", "strategy", "method"), "Least cost", tuple(MODES)),
     Col("min_delivery_pct", "Skip clients delivering under (%)", "Optional. Skip a client whose real delivery rate "
         "on that country over the last 24 hours is under this, once it has sent 50+ messages there.", False,
         ("min delivery", "minimum delivery", "min dlr", "quality threshold"), ""),
     Col("country", "Country", "Destination country for this row: name, 2-letter code or dialling code. Blank = "
         "every country.", False, ("destination", "country name", "iso", "country code"), "United Kingdom"),
     Col("network", "Network", "Optional. Only this network, by MCC-MNC (e.g. 234-15). Blank = every network in "
         "the country.", False, ("mccmnc", "mcc-mnc", "mcc mnc", "operator", "network name"), ""),
     Col("client", "Client", "The client to send these messages to, as named on the Suppliers and clients sheet.",
         True, ("vendor", "carrier", "route to", "send to", "client name", "provider"), "Acme Telecom Ltd"),
     Col("priority", "Priority", "Priority order plans: 1 is tried first, then 2 and so on. Blank = 1.", False,
         ("order", "rank", "position", "preference"), "1"),
     Col("share", "Share (%)", "Split plans: this client's share of the traffic, e.g. 70. Blank = failover only.",
         False, ("percentage", "percent", "weight", "split", "load"), "")],
    aliases=("routes", "routing", "route plan", "routing plans", "lcr"),
    apply=apply_route)


KINDS = [ACCOUNTS, SMPP_LOGINS, CONNECTIONS, ENDPOINTS, GROUPS, NUMBERS, RATES, ROUTES]
BY_KEY = {k.key: k for k in KINDS}


def _build_match():
    for k in KINDS:
        m = {}
        for c in k.cols:
            for word in (c.aliases + (c.label,)):
                m.setdefault(norm(word), c.key)
        for c in k.cols:  # a column's own key and label always win over another column's alias
            m[norm(c.key)] = c.key
            m[norm(c.label)] = c.key
        k.match = m


_build_match()


def match_column(kind, header):
    return kind.match.get(norm(header), "")


def guess_kind(sheet_name, headers):
    """The kind a sheet holds: by its name first, then by how many of its headers we recognise."""
    n = norm(sheet_name)
    for k in KINDS:
        if n and n in {norm(k.sheet), norm(k.key), *(norm(a) for a in k.aliases)}:
            return k.key
    best, best_score = "", 0
    for k in KINDS:
        found = {match_column(k, h) for h in headers} - {""}
        required = {c.key for c in k.cols if c.required}
        if not required <= found:
            continue
        score = len(found) + len(required)
        if score > best_score:
            best, best_score = k.key, score
    return best
