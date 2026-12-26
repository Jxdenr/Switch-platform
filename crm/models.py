"""CRM: suppliers and clients, and every way they connect to the switch.

One Account can be a supplier, a client or both, as in the original CRM.
"""
from django.core.validators import MinValueValidator
from django.db import models

from core.smpp import PASSWORD_LIMIT, SYSTEM_TYPE_LIMIT, USERNAME_LIMIT
from core.iplock import validate_ip_list
from core.validators import (validate_customer_url, validate_voice_address, AT_LEAST_ONE, NOT_NEGATIVE, PERCENT, PORT, VAT_PERCENT, validate_email_list,
                             validate_host)
from core.tenancy import TenantOwned
from core.validators import SmppHostValidation


def validate_smpp_status(value):
    """An SMPP command_status written in hex: 0x0 to 0xFFFFFFFF."""
    from django.core.exceptions import ValidationError
    v = (value or "").strip()
    if not v:
        return
    try:
        n = int(v, 16)
    except ValueError:
        n = -1
    if not v.lower().startswith("0x") or not 0 < n <= 0xFFFFFFFF:
        raise ValidationError("Write it in hex starting with 0x, e.g. 0x45 or 0x00000400 (not 0x0: that means accepted).")


class Account(TenantOwned):
    # What a Client is for. A numbers Client only gets traffic for the numbers (DDIs) we give them; a
    # wholesale route takes traffic to any number and is the only kind least-cost routing may pick.
    NUMBERS, ROUTE, BOTH = "numbers", "route", "both"
    CLIENT_KINDS = [(NUMBERS, "Numbers client"), (ROUTE, "Wholesale route (carrier)"), (BOTH, "Both")]
    ROUTE_KINDS = (ROUTE, BOTH)

    title = models.CharField(max_length=120)
    is_supplier = models.BooleanField(default=False)
    is_client = models.BooleanField(default=False)
    client_kind = models.CharField(
        "What this Client is for", max_length=8, choices=CLIENT_KINDS, default=NUMBERS,
        help_text="Clients only. Numbers client: they only get SMS and calls to the numbers we give them, and are "
                  "never picked as a route for other traffic. Wholesale route: they take SMS or calls to any "
                  "number at their rates, and least-cost routing may pick them. Both: one company doing both.")
    tags = models.CharField(max_length=200, blank=True)
    account_manager = models.ForeignKey(
        "auth.User", null=True, blank=True, on_delete=models.SET_NULL,
        related_name="managed_accounts", help_text="Called 'Delegate' on the old platform.",
    )
    currency = models.ForeignKey("core.Currency", null=True, blank=True, on_delete=models.PROTECT)
    payment_terms = models.ForeignKey("core.PaymentTerms", null=True, blank=True, on_delete=models.PROTECT)
    vat_rate = models.DecimalField(
        "VAT on invoices (%)", max_digits=5, decimal_places=2, null=True, blank=True, validators=VAT_PERCENT,
        help_text="Optional. Blank = the portal's rate (Settings). 0 = no VAT for this account, e.g. a "
                  "supplier abroad.")
    billing_time_zone = models.CharField(
        "Billing time zone", max_length=40, default="UTC",
        help_text="Where this account's billing days, weeks and months start and end. Use the zone in "
                  "your contract with them, usually UTC, so both sides count the same messages. It is "
                  "printed on every invoice and statement.")
    # Suppliers only: what we answer for traffic we send back (numbers that aren't ours). A supplier that
    # sends us a whole country's traffic re-routes what we refuse, but only on the codes their system
    # treats as "try the next route", so the code is chosen per supplier. See sms/refusals.py.
    SMPP_SEND_BACK = [
        ("0x0B", "0x0B Invalid destination number (ESME_RINVDSTADR), the common default"),
        ("0x45", "0x45 Submit failed (ESME_RSUBMITFAIL)"),
        ("0x08", "0x08 System error (ESME_RSYSERR)"),
        ("0x14", "0x14 Message queue full (ESME_RMSGQFUL)"),
        ("0x58", "0x58 Throttled, slow down (ESME_RTHROTTLED)"),
        ("0x1F7", "503, sent as 0x000001F7 (503 counted in decimal)"),
        ("0x503", "503, sent as 0x00000503 (503 written in hex)"),
        ("custom", "Custom code (type it below)"),
    ]
    HTTP_SEND_BACK = [(404, "404 Not Found"), (400, "400 Bad Request"), (503, "503 Service Unavailable")]
    SIP_SEND_BACK = [(404, "404 Not Found"), (503, "503 Service Unavailable"), (480, "480 Temporarily Unavailable"),
                     (403, "403 Forbidden"), (502, "502 Bad Gateway"), (604, "604 Does Not Exist Anywhere")]
    send_back_smpp = models.CharField(
        "SMS over SMPP: send back with", max_length=6, choices=SMPP_SEND_BACK, default="0x0B",
        help_text="Suppliers only. The code we answer (submit_sm_resp) when they send an SMS to a number that "
                  "isn't ours. Their system decides from this code whether to try their next route, so the right "
                  "code is whatever the Supplier asks for. 0x0B (Invalid destination number) is the common "
                  "default. Throttled makes most systems resend to us later instead of moving on. Got a request "
                  "from them? Paste it into AI help: it works out the exact code (e.g. SMS-69 = 0x45), shows "
                  "what we've been sending them, and changes it only after you say yes.")
    send_back_smpp_custom = models.CharField(
        "Custom SMPP code", max_length=10, blank=True, validators=[validate_smpp_status],
        help_text="Only used when \"Custom code\" is picked above. The exact command_status we answer, in hex, "
                  "e.g. 0x00000400 or 0x400. Use the code the supplier gives you.")
    send_back_http = models.PositiveSmallIntegerField(
        "SMS over HTTP: send back with", choices=HTTP_SEND_BACK, default=404,
        help_text="Suppliers only. The HTTP status we answer when they post an SMS for a number that isn't ours.")
    send_back_sip = models.PositiveSmallIntegerField(
        "Calls: send back with", choices=SIP_SEND_BACK, default=404,
        help_text="Suppliers only. The SIP code we answer for a call to a number that isn't ours. We know a call "
                  "is from this supplier by its origination IPs, so add them. 404 says \"not here\"; 503 says "
                  "\"can't take it\", which most switches treat as \"try the next route\".")
    send_back_undeliverable = models.BooleanField(
        "Also send back our numbers we can't deliver", default=False,
        help_text="Suppliers only. Off: an SMS or call for a number we hold is always taken, even if it isn't "
                  "given to a client or the client has no connection, and it shows in the records as No route. "
                  "On: it is sent back with the code above, so the supplier can deliver it another way. Turn on "
                  "for suppliers that send us a whole country's traffic.")
    record_sent_back = models.BooleanField(
        "Keep a record of each SMS sent back", default=True,
        help_text="Suppliers only. On: every SMS we send back is listed in SMS records as No route. Off: it isn't "
                  "stored at all, only counted per country on the SMS stats page. Turn off for suppliers that "
                  "send us a whole country's traffic, so the records hold only real messages.")
    # SMS to any number on the same bind (Jaden, 2026-12-17). A Supplier with sms_onward on sends everything on
    # one bind: an SMS for one of our numbers is "Our numbers" (revenue share, sms.Message); any other number is
    # "Wholesale" and goes to the outbound SMS router (wholesale.engine) instead of being sent back. What the
    # router can't take (no price, no route) is still sent back with the code above. See sms/streams.py.
    sms_onward = models.BooleanField(
        "Carry their SMS to numbers that aren't ours", default=False,
        help_text="Suppliers only. Off: an SMS for a number that isn't ours is sent back with the code above. On: "
                  "it is wholesale traffic, carried on to a Client at this Supplier's outbound SMS price (Outbound "
                  "SMS > Accounts), on the SAME bind they use for our numbers. SMS for our numbers still land "
                  "on our numbers. Countries with no outbound price or no Client are still sent back.")
    # Calls to any number (termination). A Supplier with voice_onward on gets the calls it sends us for
    # numbers that aren't ours carried on to Clients that take calls to any number, cheapest first, instead
    # of sending them back. See voice/onward.py.
    INCREMENTS = [("1/1", "1/1: per second"), ("6/6", "6/6: per 6 seconds"), ("30/30", "30/30: per half minute"),
                  ("60/60", "60/60: per whole minute")]
    voice_onward = models.BooleanField(
        "Carry their calls to numbers that aren't ours", default=False,
        help_text="Suppliers only. Off: a call to a number that isn't ours is sent back with the code above. On: "
                  "we carry it to a Client that takes calls to any number, cheapest first, and try the next "
                  "Client if one fails. Needs a Calls rate card (Money in) for this Supplier with the country "
                  "on it; countries not on it are still sent back.")
    voice_invalid_ivr = models.BooleanField(
        "Connect calls to invalid numbers (test calls)", default=False,
        help_text="Suppliers only. For Suppliers who make their own test calls (billing checks, route quality) to "
                  "numbers that can't exist. Off: a call to an invalid number (country code that doesn't exist, "
                  "wrong length for its country, or a range nobody uses) is sent back like any number that isn't "
                  "ours. On: we answer it and play 'Please wait' in the language of the country dialled (or the IVR "
                  "you set for that country under Voice > IVRs, 'Use for invalid numbers'). It is billed to this "
                  "Supplier per second from their Calls rate card and listed in Call records marked Invalid. Valid "
                  "numbers that aren't ours, and invalid numbers with no price on their Calls rate card (including "
                  "country codes that don't exist), are still sent back.")
    voice_invalid_max_seconds = models.PositiveIntegerField(
        "Longest call to an invalid number (seconds)", null=True, blank=True, validators=[MinValueValidator(1)],
        help_text="Suppliers only, with the setting above on. A fixed limit in seconds, e.g. 748 for 12 minutes 28 "
                  "seconds: the call is hung up then if the caller hasn't hung up first. Empty: it runs until the "
                  "caller hangs up. Only these calls; every other call is unchanged.")
    voice_allow_loss = models.BooleanField(
        "Also use Clients that cost more than they pay", default=False,
        help_text="Suppliers only, for calls we carry on. Off: a Client is used only if their price per minute is "
                  "at or below what this Supplier pays us for that country. On: dearer Clients are used too, "
                  "after the cheaper ones, e.g. to keep a route open on purpose.")
    voice_channels_in = models.PositiveIntegerField(
        "Max calls at once from this Supplier", null=True, blank=True,
        validators=[MinValueValidator(1)],
        help_text="Shared across all this Supplier’s trunks, including calls to our numbers and calls carried on. "
                  "Extra calls get SIP 503. Leave blank for no limit.")
    voice_cps = models.PositiveSmallIntegerField(
        "Max new calls per second", null=True, blank=True,
        help_text="Suppliers only. Optional. New calls from this Supplier above this many in one second are "
                  "refused with SIP 503, so a burst can't swamp the switch. Blank = no limit.")
    voice_termination = models.BooleanField(
        "Takes calls to any number", default=False,
        help_text="Wholesale routes only. On: this Client can be sent calls to any number (termination), not only calls "
                  "to our numbers given to them. Which countries and at what price come from their Calls rate "
                  "card (Money out). Leave off for Clients who only take calls to the numbers they were given.")
    voice_channels = models.PositiveIntegerField(
        "Max calls at once", null=True, blank=True,
        help_text="Clients only. Optional. The most calls we send them at the same time, counting every call "
                  "(to our numbers and carried on). Above it, a carried-on call tries the next Client and a call "
                  "to our number is refused with SIP 503. Blank = no limit.")
    send_receipts = models.BooleanField(
        "Send them delivery receipts", default=False,
        help_text="Suppliers only, for SMS they send us over SMPP. On: when an SMS asks for a receipt, we send "
                  "one back on their bind (transceiver or receiver): DELIVRD once their SMS reached the Client, "
                  "UNDELIV if it couldn't (no Client, blocked, or every try failed). Off: no receipts, which "
                  "suits Suppliers that don't need them.")
    process_insights = models.BooleanField(default=True)
    active = models.BooleanField(default=True)
    notes = models.TextField(blank=True)
    billing_email = models.CharField(
        max_length=300, blank=True, validators=[validate_email_list],
        help_text="Where statements and invoices go. Separate several addresses with commas.")
    auto_statements = models.BooleanField(
        default=False, help_text="Email each invoice (suppliers) or statement (clients) when its week or month ends.")
    created_at = models.DateTimeField(auto_now_add=True)
    last_access = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["title"]
        unique_together = [("tenant", "title")]

    def __str__(self):
        return self.title

    @property
    def list_url(self):
        return "/suppliers/" if self.is_supplier or not self.is_client else "/clients/"

    @property
    def list_label(self):
        return "Suppliers" if self.is_supplier or not self.is_client else "Clients"

    @property
    def nav_key(self):
        return "suppliers" if self.is_supplier or not self.is_client else "clients"

    @property
    def initials(self):
        """Up to two letters for the badge at the top of the account page, e.g. "Client Charlie" -> "CC"."""
        words = [w for w in self.title.replace("-", " ").split() if w[:1].isalnum()]
        return "".join(w[0] for w in words[:2]).upper() or "?"

    @property
    def tone(self):
        """Header colour of the account page: suppliers in the "into us" colour, clients in "we connect"."""
        if self.is_supplier and self.is_client:
            return ""
        return "in" if self.is_supplier else ("out" if self.is_client else "set")

    @property
    def kind(self):
        if self.is_supplier and self.is_client:
            return "Supplier & client"
        return "Supplier" if self.is_supplier else ("Client" if self.is_client else "Contact")

    @property
    def is_route(self):
        """May least-cost routing (SMS or calls to any number) pick this Client?"""
        return self.is_client and self.client_kind in self.ROUTE_KINDS

    def make_route(self):
        """Someone set this account up as a route: a numbers Client becomes a wholesale route, or Both if
        it already has numbers from us."""
        kind = self.client_kind
        if kind == self.NUMBERS:
            kind = self.BOTH if self.allocations.exists() else self.ROUTE
        type(self).objects.filter(pk=self.pk).update(client_kind=kind)
        self.client_kind = kind


class Address(TenantOwned):
    account = models.ForeignKey(Account, on_delete=models.CASCADE, related_name="addresses")
    title = models.CharField(max_length=60, default="Head office")
    address1 = models.CharField(max_length=120)
    address2 = models.CharField(max_length=120, blank=True)
    address3 = models.CharField(max_length=120, blank=True)
    postcode = models.CharField(max_length=20, blank=True)
    country = models.ForeignKey("core.Country", null=True, blank=True, on_delete=models.SET_NULL)

    def __str__(self):
        return f"{self.title}: {self.address1}"


class Contact(TenantOwned):
    TITLES = [(t, t) for t in ["Mr", "Mrs", "Miss", "Ms", "Dr", "Prof"]]
    account = models.ForeignKey(Account, on_delete=models.CASCADE, related_name="contacts")
    title = models.CharField(max_length=5, choices=TITLES, blank=True)
    first_name = models.CharField(max_length=60)
    surname = models.CharField(max_length=60, blank=True)
    email = models.EmailField(blank=True)
    telephone = models.CharField(max_length=40, blank=True)
    skype = models.CharField(max_length=80, blank=True)
    telegram = models.CharField(max_length=80, blank=True)
    whatsapp = models.CharField(max_length=40, blank=True)

    def __str__(self):
        return f"{self.first_name} {self.surname}".strip()


class BankAccount(TenantOwned):
    account = models.ForeignKey(Account, on_delete=models.CASCADE, related_name="bank_accounts")
    title = models.CharField(max_length=60)
    bank_name = models.CharField(max_length=100, blank=True)
    account_name = models.CharField(max_length=100, blank=True)
    iban = models.CharField(max_length=40, blank=True)
    swift = models.CharField(max_length=15, blank=True)
    account_number = models.CharField(max_length=30, blank=True)
    sort_code = models.CharField(max_length=10, blank=True)
    currency = models.ForeignKey("core.Currency", null=True, blank=True, on_delete=models.SET_NULL)

    def __str__(self):
        return self.title


class SmppUser(TenantOwned):
    """Someone binds TO US over SMPP. We are the SMPP server.

    A supplier binds to send us SMS for our numbers (submit_sm). A client binds to receive
    the SMS for their allocated numbers (we send them deliver_sm)."""

    SUPPLIER, CLIENT, WHOLESALE = "supplier", "client", "wholesale"
    ROLES = [(SUPPLIER, "Supplier sends SMS to us"), (CLIENT, "Client receives SMS from us"),
             (WHOLESALE, "Outbound supplier sends traffic and gets receipts")]

    account = models.ForeignKey(Account, on_delete=models.CASCADE, related_name="smpp_users")
    role = models.CharField(max_length=9, choices=ROLES, default=SUPPLIER)
    title = models.CharField(max_length=80)
    ip = models.CharField(max_length=200, blank=True, help_text="Allowed source IPs or ranges, comma separated. Blank = any.", validators=[validate_ip_list])
    username = models.CharField(max_length=16, unique=True, validators=USERNAME_LIMIT,
                                help_text="SMPP system_id the supplier binds with")
    password = models.CharField(max_length=9, validators=PASSWORD_LIMIT, help_text="SMPP passwords are max 8 chars")
    system_type = models.CharField(max_length=13, blank=True, validators=SYSTEM_TYPE_LIMIT,
                                   help_text="Called 'System ID' on the old platform")
    dlr_wait_time = models.PositiveIntegerField(default=0, help_text="Seconds to wait for a client DLR")
    enabled = models.BooleanField(default=True)
    bound = models.BooleanField(default=False, editable=False)
    open_sessions = models.PositiveIntegerField(
        default=0, editable=False,
        help_text="Connections open right now, across every SMPP server process. Bound while above 0.")
    last_status_at = models.DateTimeField(null=True, blank=True, editable=False)

    def __str__(self):
        return f"{self.title} ({self.username})"


class Smsc(TenantOwned):
    """'SMSc': WE bind to the carrier's SMSC. We are the SMPP client."""

    account = models.ForeignKey(Account, on_delete=models.CASCADE, related_name="smscs")
    title = models.CharField(max_length=80)
    ip = models.CharField(max_length=120, validators=[validate_host])
    port = models.PositiveIntegerField(default=2775, validators=PORT)
    username = models.CharField(max_length=16, validators=USERNAME_LIMIT)
    password = models.CharField(max_length=9, validators=PASSWORD_LIMIT)
    system_type = models.CharField(max_length=13, blank=True, validators=SYSTEM_TYPE_LIMIT)
    src_ton = models.PositiveSmallIntegerField(null=True, blank=True)
    dst_ton = models.PositiveSmallIntegerField(null=True, blank=True)
    transceiver = models.BooleanField(default=True)
    routing_attrs = models.CharField(max_length=200, blank=True)
    enforce_dlr = models.BooleanField(default=False)
    enabled = models.BooleanField(default=True)
    bound = models.BooleanField(default=False, editable=False)
    last_status_at = models.DateTimeField(null=True, blank=True, editable=False)
    # True until the background job has pushed the latest settings to Jasmin.
    needs_push = models.BooleanField(default=True, editable=False)

    class Meta:
        verbose_name = "SMSC"

    def save(self, *args, **kwargs):
        # Any save from a form means Jasmin may be out of date. Status updates use .update(),
        # which skips this.
        self.needs_push = True
        if kwargs.get("update_fields") is not None:
            kwargs["update_fields"] = set(kwargs["update_fields"]) | {"needs_push"}
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.title} ({self.ip}:{self.port})"

    @property
    def connector_id(self):
        return f"smsc{self.pk}"


class Prefix(TenantOwned):
    account = models.ForeignKey(Account, on_delete=models.CASCADE, related_name="prefixes")
    prefix = models.CharField(max_length=20)

    class Meta:
        verbose_name_plural = "prefixes"

    def __str__(self):
        return self.prefix


def _new_key():
    import secrets
    return secrets.token_urlsafe(24)


class HttpUser(TenantOwned):
    """A supplier sends us SMS over HTTP instead of SMPP (the HTTP 'bind').

    They call /api/sms/inbound/ with this key and to, from and message."""

    account = models.ForeignKey(Account, on_delete=models.CASCADE, related_name="http_users")
    title = models.CharField(max_length=80)
    api_key = models.CharField(max_length=64, unique=True, default=_new_key)
    ip = models.CharField(max_length=200, blank=True, help_text="Allowed source IPs or ranges, comma separated. Blank = any.", validators=[validate_ip_list])
    enabled = models.BooleanField(default=True)
    last_used = models.DateTimeField(null=True, blank=True, editable=False)

    class Meta:
        verbose_name = "HTTP user"

    def __str__(self):
        return self.title

    def allows(self, ip):
        from core.iplock import ip_allowed
        return ip_allowed(self.ip, ip)


class ClientSmsc(SmppHostValidation, TenantOwned):
    """WE bind to a client's own SMPP server and send them the SMS for their numbers (submit_sm).

    For clients whose platform expects suppliers to connect to it, instead of binding to us.
    When a client has one switched on, their SMS go this way rather than over their bind to us.
    The built-in SMPP server process keeps the connection (see sms/client_push.py), not Jasmin."""

    account = models.ForeignKey(Account, on_delete=models.CASCADE, related_name="client_smscs")
    title = models.CharField(max_length=80)
    host = models.CharField(max_length=120, validators=[validate_host])
    port = models.PositiveIntegerField(default=2775, validators=PORT)
    username = models.CharField(max_length=16, validators=USERNAME_LIMIT)
    password = models.CharField(max_length=9, validators=PASSWORD_LIMIT)
    system_type = models.CharField(max_length=13, blank=True, validators=SYSTEM_TYPE_LIMIT)
    transceiver = models.BooleanField(default=True)
    tps = models.PositiveSmallIntegerField(default=10, validators=AT_LEAST_ONE)
    enabled = models.BooleanField(default=True)
    bound = models.BooleanField(default=False, editable=False)
    last_status_at = models.DateTimeField(null=True, blank=True, editable=False)
    last_error = models.CharField(max_length=300, blank=True, editable=False)

    class Meta:
        verbose_name = "client SMSC"

    def __str__(self):
        return f"{self.title} ({self.host}:{self.port})"


class HttpEndpoint(TenantOwned):
    """'SMS HTTP': where we push inbound SMS for a client."""

    account = models.ForeignKey(Account, on_delete=models.CASCADE, related_name="http_endpoints")
    title = models.CharField(max_length=80)
    url = models.URLField(max_length=400, validators=[validate_customer_url])
    method = models.CharField(max_length=4, choices=[("GET", "GET"), ("POST", "POST")], default="POST")
    to_param = models.CharField(max_length=40, default="to")
    from_param = models.CharField(max_length=40, default="from")
    message_param = models.CharField(max_length=40, default="message")
    uuid_param = models.CharField(max_length=40, default="uuid")
    enabled = models.BooleanField(default=True)

    def __str__(self):
        return self.title


class Notification(TenantOwned):
    account = models.ForeignKey(Account, on_delete=models.CASCADE, related_name="notifications")
    url = models.URLField(max_length=400, validators=[validate_customer_url])

    def __str__(self):
        return self.url


class NotificationEvent(TenantOwned):
    """One event we POST (as JSON) to each of an account's Notification URLs, retried with back-off
    by the forward_pending worker. Only made when the account has at least one URL."""

    BIND_UP, BIND_DOWN, LIMIT, LOW_BALANCE = "bind.up", "bind.down", "limit.reached", "balance.low"
    notification = models.ForeignKey(Notification, on_delete=models.CASCADE, related_name="events")
    event = models.CharField(max_length=30)
    key = models.CharField(max_length=120, blank=True, help_text="Stops the same event repeating in one day")
    data = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    attempts = models.PositiveSmallIntegerField(default=0)
    last_attempt_at = models.DateTimeField(null=True, blank=True)
    sent_at = models.DateTimeField(null=True, blank=True)
    last_error = models.CharField(max_length=200, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.event} -> {self.notification}"


def validate_tech_prefix(value):
    import re
    from django.core.exceptions import ValidationError
    if not re.fullmatch(r"[0-9#*+]{0,32}", value):
        raise ValidationError("Use only digits, #, * and + in the tech prefix.")


class OriginationIp(TenantOwned):
    """Voice: IPs calls will come from."""

    account = models.ForeignKey(Account, on_delete=models.CASCADE, related_name="origination_ips")
    title = models.CharField(max_length=80)
    ip = models.GenericIPAddressField()
    ip_type = models.CharField(max_length=5, choices=[("B", "B-Num"), ("A", "A-Num")], default="B")

    strip_prefix = models.CharField(max_length=32, blank=True, default="", validators=[validate_tech_prefix],
                                    help_text="Remove this exact prefix once if present. Use digits, #, * or +.")
    number_format = models.CharField(max_length=16, choices=[("international", "International"), ("national", "National")],
                                     default="international", blank=True,
                                     help_text="Use National when this Supplier sends local numbers. International keeps the existing format.")
    country = models.ForeignKey("core.Country", null=True, blank=True, on_delete=models.PROTECT,
                                help_text="Country for national numbers on this trunk. Also applies to caller matching in A-number mode.")

    def clean(self):
        from core.tenancy import current_id

        super().clean()
        from django.core.exceptions import ValidationError
        if self.number_format == "national" and not (self.country_id and self.country.iso2):
            raise ValidationError({"country": "Choose a country with a two-letter country code for national numbers."})
        self.number_format = self.number_format or "international"
        if self.ip:
            try:
                validate_voice_address(self.ip)  # form saves only, never the save() path (#355)
            except ValidationError as exc:
                raise ValidationError({"ip": exc.messages}) from exc
        tenant_id = self.tenant_id or current_id()
        if tenant_id is None and self.account_id:
            tenant_id = Account.unscoped.filter(pk=self.account_id).values_list("tenant_id", flat=True).first()
        if tenant_id is not None and self.ip:
            self._check_owner(tenant_id)

    def _check_owner(self, tenant_id, *, lock=False):
        from django.core.exceptions import ValidationError
        from django.db import connection

        # Validate before querying an inet column, even when another form field failed.
        try:
            self.ip = self._meta.get_field("ip").clean(self.ip, self)
        except ValidationError as exc:
            raise ValidationError({"ip": exc}) from exc
        # Concurrent forms can both pass validation. Serialize the final check
        # per canonical IP inside the save transaction, even for a first insert.
        if lock and connection.vendor == "postgresql":
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_advisory_xact_lock(hashtext('voice.origin'), hashtext(%s))",
                               [self.ip])
        # Platform-wide ownership check. Never disclose the other account or portal.
        if OriginationIp.unscoped.filter(ip=self.ip).exclude(tenant_id=tenant_id).exists():
            raise ValidationError({"ip": "This IP is already used by another portal on this switch"})

    def save(self, *args, **kwargs):
        from django.db import transaction
        from core.tenancy import stamp

        stamp(self, kwargs.get("update_fields"))
        with transaction.atomic():
            self._check_owner(self.tenant_id, lock=True)
            return super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.title} {self.ip}"


def validate_sip_target(value):
    """An IP or host name, with an optional :port. The voice switch dials exactly this."""
    from django.core.exceptions import ValidationError

    from voice.routing import TARGET_RE
    v = (value or "").strip()
    port = v.rsplit(":", 1)[1] if ":" in v and not v.endswith("]") else ""
    if not TARGET_RE.match(v) or (port and not 0 < int(port) < 65536):
        raise ValidationError("Enter an IP address or host name, with :port only if it isn't 5060, "
                              "e.g. 203.0.113.20 or 203.0.113.20:5080. No sip: or spaces.")


class TerminationIp(TenantOwned):
    """Voice: IPs we send calls to, in fail-over order."""

    account = models.ForeignKey(Account, on_delete=models.CASCADE, related_name="termination_ips")
    title = models.CharField(max_length=80)
    ip = models.CharField(max_length=120, validators=[validate_sip_target, validate_voice_address])
    trunk = models.CharField(max_length=48, blank=True, default="")
    priority = models.PositiveSmallIntegerField(default=1)
    tech_prefix = models.CharField(max_length=32, blank=True, default="", validators=[validate_tech_prefix],
        help_text="Optional digits, #, * or + placed before the formatted number, for example 1234#.")
    number_format = models.CharField(max_length=12, blank=True, default="",
        choices=[("", "International without +"), ("plus", "International with +"),
                 ("00", "International with 00"), ("national", "National")],
        help_text="How this Client expects numbers. National uses local dialling rules, such as a leading 0 in the UK.")
    caller_id_format = models.CharField(max_length=12, blank=True, default="",
        choices=[("", "As received"), ("digits", "International digits"),
                 ("plus", "+ international"), ("national", "National")],
        help_text="How to present the caller ID on this address. Withheld and alphanumeric IDs stay unchanged.")
    transport = models.CharField(max_length=3, blank=True, default="",
        choices=[("", "UDP (default)"), ("tcp", "TCP")],
        help_text="How to send SIP signalling to this address. Choose the transport agreed with the Client.")

    def clean(self):
        super().clean()
        from django.core.exceptions import ValidationError
        from core.trunks import valid_trunk
        if not valid_trunk(self.trunk):
            raise ValidationError({"trunk": "Use a simple trunk name or leave blank for Main."})

    class Meta:
        ordering = ["priority"]

    def __str__(self):
        return f"{self.title} {self.ip}"


class Document(TenantOwned):
    """A monthly invoice (to a supplier, for traffic they sent us) or statement (to a client,
    for traffic we passed to them). Totals are frozen when the document is created."""

    INVOICE, STATEMENT = "invoice", "statement"
    KINDS = [(INVOICE, "Invoice"), (STATEMENT, "Statement")]

    account = models.ForeignKey(Account, on_delete=models.PROTECT, related_name="documents")
    kind = models.CharField(max_length=9, choices=KINDS)
    number = models.CharField(max_length=30, unique=True)
    period_start = models.DateField()
    period_end = models.DateField()
    currency = models.CharField(max_length=3, blank=True)
    sms_count = models.PositiveIntegerField(default=0)
    sms_amount = models.DecimalField(max_digits=14, decimal_places=5, default=0)
    out_sms_count = models.PositiveIntegerField("Outbound SMS", default=0,
                                                help_text="Wholesale messages the account sent through us")
    out_sms_amount = models.DecimalField(max_digits=14, decimal_places=5, default=0)
    calls = models.PositiveIntegerField(default=0)
    minutes = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    voice_amount = models.DecimalField(max_digits=14, decimal_places=5, default=0)
    total = models.DecimalField(max_digits=14, decimal_places=2, default=0)  # before VAT
    vat_rate = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    vat_amount = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    due_date = models.DateField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    sent_at = models.DateTimeField(null=True, blank=True)
    sent_to = models.CharField(max_length=300, blank=True)
    last_error = models.CharField(max_length=300, blank=True)
    paid_on = models.DateField(
        null=True, blank=True,
        help_text="When the money arrived (invoice) or was paid out (statement). Set on Invoices and statements.")
    paid_note = models.CharField(max_length=120, blank=True, help_text="E.g. a bank reference.")

    class Meta:
        ordering = ["-period_start", "kind"]
        unique_together = [("account", "kind", "period_start", "currency")]  # one per currency (#118)

    def __str__(self):
        return f"{self.get_kind_display()} {self.number}"

    @property
    def total_due(self):
        return self.total + self.vat_amount

    @property
    def period_label(self):
        """"December 2026" for a month, "1 to 7 Dec 2026" for a week."""
        if self.period_start.day == 1 and (self.period_end - self.period_start).days >= 27:
            return f"{self.period_start:%B %Y}"
        return f"{self.period_start.day} {self.period_start:%b} to {self.period_end.day} {self.period_end:%b %Y}"


class RecordTotal(TenantOwned):
    """One month's totals for one account, written just before that month's single SMS and call
    records are cleared (core.retention). This is what is left of a cleared month, so it is never
    changed or deleted afterwards."""

    SMS_IN, VOICE, SMS_OUT = "sms_in", "voice", "sms_out"
    TRAFFIC = [(SMS_IN, "SMS to numbers"), (VOICE, "Voice calls"), (SMS_OUT, "Outbound SMS")]
    ROLES = [("supplier", "Supplier"), ("client", "Client"), ("customer", "Customer"), ("vendor", "Vendor")]

    month = models.DateField(db_index=True)
    traffic = models.CharField(max_length=7, choices=TRAFFIC)
    role = models.CharField(max_length=8, choices=ROLES)
    account = models.ForeignKey(Account, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    account_name = models.CharField(max_length=120, blank=True)  # kept even if the account is deleted later
    currency = models.CharField(max_length=3, blank=True)
    count = models.PositiveIntegerField(default=0)
    completed = models.PositiveIntegerField(default=0)  # delivered messages / connected calls
    minutes = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    amount = models.DecimalField(max_digits=16, decimal_places=5, default=0)

    class Meta:
        ordering = ["-month", "traffic", "role", "account_name"]

    def __str__(self):
        return f"{self.month:%Y-%m} {self.get_traffic_display()} {self.account_name}"
