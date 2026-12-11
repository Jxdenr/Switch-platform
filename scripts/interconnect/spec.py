"""What the two interconnect forms ask, field by field.

One list per form. Each item is a section, a note, a row of fields or a small table. The PDF
builder (make_forms.py) lays them out; the reader (to_import.py) uses the same field names to
turn a returned form into the batch import workbook. Every field maps to something the portal
stores: nothing is asked "just in case".
"""
import ast
import pathlib
from dataclasses import dataclass, field
from zoneinfo import available_timezones

ROOT = pathlib.Path(__file__).resolve().parents[2]
OUR_IP = "15.235.120.18"
SMPP_PORT = "2775"
SIP_PORT = "5060"


def _seed_list(name):
    """COUNTRIES / CURRENCIES straight from seed_lookups.py, so the forms list exactly what the switch knows."""
    src = (ROOT / "core/management/commands/seed_lookups.py").read_text()
    for node in ast.parse(src).body:
        if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == name:
            return ast.literal_eval(node.value)
    raise LookupError(name)


COUNTRIES = [c[0] for c in _seed_list("COUNTRIES")]
CURRENCIES = [f"{code} - {name}" for code, name, _ in _seed_list("CURRENCIES")]
GBP = next(c for c in CURRENCIES if c.startswith("GBP "))
TIME_ZONES = ["UTC"] + sorted(z for z in available_timezones() if "/" in z and not z.startswith(("Etc/", "SystemV/")))

# Payment terms as set up on the switch (seed_lookups), in words. The short name before ":" is what the import needs.
TERMS = ["30/45: invoiced monthly, pay within 45 days", "30/30: invoiced monthly, pay within 30 days",
         "7/7/7: invoiced weekly, pay within 7 days", "1: invoiced weekly, pay within 1 day"]
# SMPP number formats, the same words the portal uses (crm/views.py TON_CHOICES / NPI_CHOICES).
TON = ["Automatic (recommended)", "Unknown (0)", "International, e.g. 447700900123 (1)",
       "National, e.g. 07700900123 (2)", "Network specific (3)", "Subscriber number (4)",
       "Sender name, e.g. MYBRAND (5)", "Short code (6)"]
NPI = ["Automatic (recommended)", "Unknown (0)", "Phone number, E.164 (1)", "National (8)", "Private (9)"]
BIND = ["Transceiver: one connection (recommended)", "Transmitter + receiver: two connections"]
ROUTE_TYPES = ["Direct to the network", "SIM", "Premium", "Wholesale (via another carrier)", "Other"]


@dataclass
class F:
    key: str
    label: str
    help: str = ""
    kind: str = "text"          # text | long | choice | check
    options: list = field(default_factory=list)
    default: str = ""
    width: float = 1.0          # share of the row
    required: bool = False
    password: bool = False


@dataclass
class Section:
    title: str
    intro: str = ""


@dataclass
class Note:
    text: str
    title: str = ""


@dataclass
class Row:
    fields: list


@dataclass
class Table:
    prefix: str
    cols: list                  # F items; keys become f"{prefix}{n}_{key}"
    rows: int
    help: str = ""


def contact(prefix, who, why):
    return [Note(why, who),
            Row([F(f"{prefix}_name", "Full name", "First and last name.", width=.5),
                 F(f"{prefix}_email", "Email", "Work email address.", width=.5)]),
            Row([F(f"{prefix}_phone", "Phone", "With country code, e.g. +44 20 7946 0000.", width=1 / 3),
                 F(f"{prefix}_whatsapp", "WhatsApp", "Optional. Number with country code.", width=1 / 3),
                 F(f"{prefix}_telegram", "Telegram", "Optional. Their username, e.g. @samlee.", width=1 / 3)])]


COMPANY = [
    Section("1. Your company", "Who you are, as it should appear on invoices and statements."),
    Row([F("company_name", "Company name", "Your registered company name, exactly as it should appear on "
           "invoices.", required=True)]),
    Row([F("address1", "Address", "Building and street.", width=.5),
         F("address2", "Town or city", "", width=.5)]),
    Row([F("address3", "County, state or region", "Optional.", width=.5),
         F("postcode", "Postcode or ZIP", "", width=.5)]),
    Row([F("country", "Country", "Where the company is registered.", "choice", COUNTRIES, "United Kingdom")]),
    Section("2. People we can contact"),
    *contact("main", "Main contact", "The person who agrees prices and the business side."),
    *contact("noc", "Technical contact (NOC)",
             "Who we call when a connection drops or messages stop. Ideally someone reachable 24/7."),
]


def billing(we_pay_when):
    return [
        Section("3. Billing", "How you're invoiced. Prices are per message (and per minute for calls)."),
        Row([F("currency", "Currency", "The currency your prices and invoices are in.", "choice", CURRENCIES,
               GBP, width=.5),
             F("payment_terms", "Payment terms", "How often you're invoiced and how long there is to pay. "
               "Leave as it is unless we've agreed something else.", "choice", TERMS, TERMS[0], width=.5)]),
        Row([F("billing_email", "Billing email", "Where invoices and statements go. More than one address? "
               "Separate them with commas.", required=True, width=.6),
             F("billing_time_zone", "Billing time zone", "When your billing day starts and ends. Most "
               "carriers use UTC.", "choice", TIME_ZONES, "UTC", width=.4)]),
        Note(f"Fill these in only if {we_pay_when}. We pay to this account.", "Your bank details"),
        Row([F("bank_name", "Bank name", "e.g. Barclays.", width=.5),
             F("bank_account_name", "Account name", "The name the account is held in.", width=.5)]),
        Row([F("bank_iban", "IBAN", "International account number. Needed for most payments from abroad.",
               width=.6),
             F("bank_swift", "SWIFT / BIC", "The bank's 8 or 11 character code.", width=.4)]),
        Row([F("bank_account_number", "Account number", "Local account number, if you have no IBAN.", width=.5),
             F("bank_sort_code", "Sort code", "UK accounts only, e.g. 60-16-13.", width=.5)]),
    ]


def your_ips(key, what):
    return Row([F(key, "Your IP addresses", f"The public IP addresses {what} will come from, separated by "
                  "commas. Ranges like 203.0.113.0/24 are fine. We only accept these.", "long")])


def our_smpp(they_get):
    return Note(f"Our server: {OUR_IP}, SMPP port {SMPP_PORT}, one connection (transceiver). We set up your "
                f"login and send you {they_get} after we receive this form.", "How you connect to us")


def their_server(prefix, purpose, extra=()):
    """An SMPP server of theirs that we connect to."""
    return [
        Note(f"Please allow our IP address {OUR_IP} to connect to your server before sending this form back.",
             f"Your SMPP server ({purpose})"),
        Row([F(f"{prefix}_host", "Server address", "IP address or host name, e.g. 198.51.100.7.", width=.5),
             F(f"{prefix}_port", "Port", "Usually 2775.", default="2775", width=.2),
             F(f"{prefix}_system_type", "System type", "Leave blank unless your server needs one.", width=.3)]),
        Row([F(f"{prefix}_system_id", "Username (System ID)", "The login you've made for us. 15 characters "
               "at most.", width=.5),
             F(f"{prefix}_password", "Password", "8 characters at most (SMPP's limit). You can leave this "
               "blank and send it to us separately, e.g. by WhatsApp.", width=.5, password=True)]),
        Row([F(f"{prefix}_bind", "Connection type", "Leave on one connection unless your server needs two.",
               "choice", BIND, BIND[0])]),
        *extra,
    ]


ALERTS = Row([F("alert_url", "Alerts web address", "Optional. A web address of yours (https://...) that we "
                "send a short JSON message to when your connection drops or comes back, or a limit stops "
                "traffic.")])
NOTES = Row([F("notes", "Anything else we should know", "Optional. Anything that didn't fit above.", "long")])


SUPPLIER = [
    *COMPANY,
    *billing("we will pay you, i.e. you ticked \"You deliver our outbound SMS\""),
    Section("4. What you'll do with us", "Tick everything that applies. Then fill in only the sections for "
            "what you ticked."),
    Row([F("svc_numbers", "You give us phone numbers and send us the SMS that arrive on them (you pay us per "
           "SMS). Fill in sections 5 and 6.", kind="check")]),
    Row([F("svc_voice", "You also send us calls to those numbers (you pay us per minute). Also fill in "
           "section 7.", kind="check")]),
    Row([F("svc_termination", "You deliver our outbound SMS to mobile networks (we pay you per message). "
           "Fill in section 8.", kind="check")]),

    Section("5. How you'll send us the SMS for your numbers", "Only if you give us numbers."),
    Row([F("in_method", "How you'll send them", "Most suppliers connect to our server.", "choice",
           ["You connect to our server (SMPP)", "We connect to your server (SMPP)",
            "You send them to our web API (HTTP)"], "You connect to our server (SMPP)")]),
    Note("If you connect to our server or use our web API, give the addresses you'll connect from. "
         f"Our server: {OUR_IP}, SMPP port {SMPP_PORT}. We send you your login (or API key) after we receive "
         "this form.", "You connect to us"),
    your_ips("in_ips", "your connection"),
    *their_server("smsc", "only if we connect to you", [
        Row([F("smsc_src_ton", "Sender number type", "What kind of sender your messages carry. Leave on "
               "Automatic unless your server needs a set value.", "choice", TON, TON[0], width=.5),
             F("smsc_dst_ton", "Recipient number type", "How the number messages are sent to is written. "
               "Leave on Automatic unless your server needs a set value.", "choice", TON, TON[0], width=.5)])]),

    Section("6. Your number ranges", "One line for each range of numbers you're giving us. Prices are what "
            "you pay us, in your billing currency."),
    Table("range", [
        F("country", "Country", "Where the numbers are.", "choice", ["Choose..."] + COUNTRIES, width=.3),
        F("network", "Mobile network", "Optional, e.g. Vodafone.", width=.24),
        F("sms_price", "Price per SMS", "What you pay us for each SMS, e.g. 0.005.", width=.2),
        F("call_price", "Price per minute", "Calls only. Blank if no calls.", width=.2)], 6,
        "Send the numbers themselves as a spreadsheet or CSV with this form: one number per line, with "
        "the country code (e.g. 447700900123), next to the line number (1 to 6) of its range in this table."),

    Section("7. Calls you send us", "Only if you send us calls."),
    Note(f"Send calls to {OUR_IP}, SIP port {SIP_PORT} (UDP), with numbers in international format, "
         "e.g. 447700900123. We only accept calls from the addresses below.", "Where calls go"),
    Row([F("voice_ip1", "Call IP address 1", "An address your calls come from, e.g. 203.0.113.10.", width=.5),
         F("voice_ip2", "Call IP address 2", "Optional.", width=.5)]),
    Row([F("voice_ip3", "Call IP address 3", "Optional.", width=.5),
         F("voice_ip4", "Call IP address 4", "Optional.", width=.5)]),
    Row([F("voice_match", "Which number is ours", "How we tell which of our numbers a call is for. Almost "
           "always the number dialled.", "choice",
           ["The number dialled (B-number)", "The caller's number (A-number)"], "The number dialled (B-number)")]),

    Section("8. Delivering our outbound SMS", "Only if you deliver our SMS to mobile networks."),
    *their_server("vendor", "we send our SMS to it", [
        Row([F("vendor_tps", "Messages per second", "The most messages per second you accept from us.",
               default="10", width=1 / 3),
             F("vendor_window", "Messages in flight", "How many we may send before waiting for your replies. "
               "10 suits most servers.", default="10", width=1 / 3),
             F("vendor_route_type", "Type of route", "How your route reaches the networks.", "choice",
               ROUTE_TYPES, ROUTE_TYPES[0], width=1 / 3)]),
        Row([F("vendor_src_ton", "Sender number type", "Leave on Automatic: we pick it for each sender "
               "(brand name or phone number). Change only if your server needs a set value.", "choice", TON,
               TON[0], width=.5),
             F("vendor_src_npi", "Sender number plan", "Goes with the sender number type. Leave on Automatic "
               "unless your server needs a set value.", "choice", NPI, NPI[0], width=.5)])]),
    Note("Send your price list with this form as a spreadsheet or CSV: country, network (its MCC-MNC, e.g. "
         "234-15, or blank for the whole country) and price per message. Delivery receipts: we pass yours "
         "to our customers exactly as you send them.", "Your prices"),

    Section("9. Last bits"),
    ALERTS,
    NOTES,
]


CLIENT = [
    *COMPANY,
    *billing("we will pay you, i.e. you ticked \"You receive SMS on numbers we give you\""),
    Section("4. What you'll do with us", "Tick everything that applies. Then fill in only the sections for "
            "what you ticked."),
    Row([F("svc_receive", "You receive SMS on phone numbers we give you (we pay you per SMS). Fill in "
           "section 5.", kind="check")]),
    Row([F("svc_calls", "You also receive calls on those numbers (we pay you per minute). Fill in section 6.",
           kind="check")]),
    Row([F("svc_send", "You send us SMS to deliver to mobile phones (you pay us per message). Fill in "
           "section 7.", kind="check")]),

    Section("5. How you'll receive SMS from us", "Only if you receive SMS on our numbers."),
    Row([F("out_method", "How you'll receive them", "Most clients connect to our server.", "choice",
           ["You connect to our server (SMPP)", "We send each SMS to your web address (HTTP)"],
           "You connect to our server (SMPP)")]),
    our_smpp("your username and password"),
    your_ips("recv_ips", "your connection"),
    Note("Only if you picked \"We send each SMS to your web address\". We call it once for each SMS.",
         "Your web address"),
    Row([F("http_url", "Web address", "Where we deliver each SMS, starting https://.", width=.8),
         F("http_method", "Send as", "POST suits almost everyone.", "choice", ["POST", "GET"], "POST", width=.2)]),
    Row([F("http_to", "Name for the recipient", "Change only if your system expects another name.",
           default="to", width=.25),
         F("http_from", "Name for the sender", "As above.", default="from", width=.25),
         F("http_message", "Name for the text", "As above.", default="message", width=.25),
         F("http_uuid", "Name for the message ID", "As above.", default="uuid", width=.25)]),
    Row([F("wanted", "Numbers you'd like", "Which countries, and roughly how many numbers in each.", "long")]),

    Section("6. Calls we send you", "Only if you receive calls on our numbers."),
    Note(f"Calls come from {OUR_IP}. Please allow that address. We use SIP port {SIP_PORT} unless you "
         "give another port after the address, e.g. 203.0.113.20:5080.", "Where we send calls"),
    Row([F("term_ip1", "First address", "Where we send calls first, e.g. 203.0.113.20 or sip.example.com.",
           width=1 / 3),
         F("term_ip2", "Second address", "Optional. Tried if the first fails.", width=1 / 3),
         F("term_ip3", "Third address", "Optional. Tried if the second fails.", width=1 / 3)]),

    Section("7. Sending us SMS", "Only if you send us SMS to deliver."),
    Row([F("send_method", "How you'll send them", "Pick one. You can add the other later.", "choice",
           ["You connect to our server (SMPP)", "You send them to our web API (HTTP)"],
           "You connect to our server (SMPP)")]),
    Note(f"Our server: {OUR_IP}, SMPP port {SMPP_PORT}, one connection (transceiver). We send you your login "
         "(or API key) and our prices after we receive this form. Delivery receipts come back exactly as the "
         "network gives them, never made up.", "How you connect to us"),
    your_ips("send_ips", "your messages"),
    Row([F("send_tps", "Messages per second", "The most messages per second you'll send. We refuse any above "
           "this, so leave some room.", default="20", width=.3),
         F("send_dlr_url", "Delivery receipt web address", "Web API only, optional. Where we send delivery "
           "receipts, starting https://. Blank = you don't want them.", width=.7)]),
    Row([F("send_senders", "Sender names and numbers", "Optional. The sender names (e.g. MYBRAND) or numbers "
           "you'll send from, separated by commas. If you fill this in, we only accept these.", "long")]),

    Section("8. Last bits"),
    ALERTS,
    NOTES,
]

FORMS = {"supplier": ("Supplier interconnect form", SUPPLIER),
         "client": ("Client interconnect form", CLIENT)}
