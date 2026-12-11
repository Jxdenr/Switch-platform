"""What the two interconnect forms ask: only what sets up the bind, plus billing and technical
contacts. One page each. make_forms.py lays them out; to_import.py reads a returned form by the
same field names."""
from dataclasses import dataclass, field

OUR_IP = "15.235.120.18"
SMPP_PORT = "2775"
SIP_PORT = "5060 (UDP)"
RTP_PORTS = "UDP 16384-32767"
OUR_LOGIN = ("Konek123", "Konek12*")  # the login we ask each supplier to make for us (SMPP: password max 8)
BIND = ["Transceiver", "Transmitter + receiver"]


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
    small: bool = False


@dataclass
class Note:
    text: str
    title: str = ""


@dataclass
class Ours:
    """Our side, filled in already: (label, value) pairs shown as a grid."""
    pairs: list


@dataclass
class Row:
    fields: list


@dataclass
class Table:
    prefix: str
    cols: list                  # F items; keys become f"{prefix}{n}_{key}"
    rows: int
    help: str = ""


def contact(prefix, who):
    return [Section(who, small=True),
            Row([F(f"{prefix}_name", "Name", "Who to talk to.", width=1 / 3),
                 F(f"{prefix}_email", "Email", "", width=1 / 3),
                 F(f"{prefix}_phone", "Phone / WhatsApp", "With country code.", width=1 / 3)])]


def our_details(kind, us):
    """us: company, billing and noc as (name, email, phone). Pairs fill two columns, row by row."""
    billing = tuple(us.get("billing", ())) + ("", "", "")
    noc = tuple(us.get("noc", ())) + ("", "", "")
    pairs = [("Company", us.get("company") or "-")]
    if billing[:3] == noc[:3]:
        pairs += [("Contact (billing and NOC)", billing[0] or "-"), ("Email", billing[1] or "-"),
                  ("Phone", billing[2] or "-")]
    else:
        pairs += [("", ""), ("Billing contact", billing[0] or "-"), ("Technical contact (NOC)", noc[0] or "-"),
                  ("Billing email", billing[1] or "-"), ("NOC email", noc[1] or "-"),
                  ("Billing phone", billing[2] or "-"), ("NOC phone", noc[2] or "-")]
    if kind == "supplier":
        pairs += [("SMPP IP (please allow)", OUR_IP), ("SMPP port", SMPP_PORT),
                  ("System ID", OUR_LOGIN[0]), ("Password", OUR_LOGIN[1])]
    else:
        pairs += [("SMPP IP", OUR_IP), ("SMPP port", SMPP_PORT),
                  ("Bind type", "Transceiver"), ("System ID / password", "You choose, below")]
    pairs += [("SIP IP", OUR_IP), ("SIP port", SIP_PORT), ("Media (RTP)", RTP_PORTS)]
    return [Section("Our details"), Ours(pairs), Section("Your details")]


START = [
    Row([F("company_name", "Company name", "As it should appear on invoices.", required=True)]),
    *contact("billing", "Billing contact"),
    *contact("noc", "Technical contact (NOC)"),
]

SUPPLIER = [
    *START,
    Section("SMPP bind (your server, which we connect to)", small=True),
    Row([F("smsc_host", "IP / host", "", width=.5),
         F("smsc_port", "Port", "Your SMPP port.", width=.2),
         F("smsc_tps", "Max TPS", "", width=.3)]),
    Row([F("smsc_system_id", "System ID", "Change only if you made a different one.", default=OUR_LOGIN[0],
           width=.5),
         F("smsc_password", "Password", "Max 8 characters.", default=OUR_LOGIN[1], width=.5, password=True)]),
    Row([F("smsc_system_type", "System type", "Only if you need one.", width=.5),
         F("smsc_bind", "Bind type", "", "choice", BIND, BIND[0], width=.5)]),
    Section("SIP bind (you send calls to us)", small=True),
    Row([F("voice_ips", "Your SIP IPs", "The IPs your calls come from, separated by commas. Leave blank if "
           "no voice.")]),
    Row([F("notes", "Notes", "Optional.")]),
]

CLIENT = [
    *START,
    Section("SMPP bind (you connect to our server above)", small=True),
    Row([F("client_system_id", "System ID you'd like", "Letters and numbers, max 15.", width=.5),
         F("client_password", "Password you'd like", "Max 8 characters.", width=.5, password=True)]),
    Row([F("recv_ips", "Your IP addresses", "The IPs you'll connect from, separated by commas.", width=.7),
         F("send_tps", "Max TPS", "Optional.", width=.3)]),
    Section("SIP bind (we send calls to you)", small=True),
    Row([F("term_ip1", "Your SIP IP / host", "Where we send calls. Leave blank if no voice.", width=.4),
         F("term_port", "Port", "Usually 5060.", width=.2),
         F("term_ip2", "Backup IP / host", "Optional. Tried if the first fails.", width=.4)]),
    Row([F("notes", "Notes", "Optional.")]),
]

FORMS = {"supplier": ("Supplier interconnect form", SUPPLIER),
         "client": ("Client interconnect form", CLIENT)}
