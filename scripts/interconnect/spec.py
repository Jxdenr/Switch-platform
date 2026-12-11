"""What the two interconnect forms ask: only what sets up the bind, plus billing and technical
contacts. One page each. make_forms.py lays them out; to_import.py reads a returned form by the
same field names."""
from dataclasses import dataclass, field

OUR_IP = "15.235.120.18"
SMPP_PORT = "2775"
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


def contact(prefix, who):
    return [Section(who),
            Row([F(f"{prefix}_name", "Name", "Who to talk to.", width=1 / 3),
                 F(f"{prefix}_email", "Email", "", width=1 / 3),
                 F(f"{prefix}_phone", "Phone / WhatsApp", "With country code.", width=1 / 3)])]


START = [
    Row([F("company_name", "Company name", "As it should appear on invoices.", required=True)]),
    *contact("billing", "Billing contact"),
    *contact("noc", "Technical contact (NOC)"),
]

SUPPLIER = [
    *START,
    Section("SMPP bind", f"We connect to your server. Please allow our IP {OUR_IP}."),
    Row([F("smsc_host", "IP / host", "", width=.5),
         F("smsc_port", "Port", "", default="2775", width=.2),
         F("smsc_tps", "Max TPS", "", width=.3)]),
    Row([F("smsc_system_id", "System ID", "", width=.5),
         F("smsc_password", "Password", "Max 8 characters.", width=.5, password=True)]),
    Row([F("smsc_system_type", "System type", "Only if you need one.", width=.5),
         F("smsc_bind", "Bind type", "", "choice", BIND, BIND[0], width=.5)]),
    Row([F("notes", "Notes", "Optional.", "long")]),
]

CLIENT = [
    *START,
    Section("SMPP bind", f"You connect to us: {OUR_IP}, port {SMPP_PORT}, transceiver. We'll send you "
            "your System ID and password."),
    Row([F("recv_ips", "Your IP addresses", "The IPs you'll connect from, separated by commas.", "long")]),
    Row([F("send_tps", "Max TPS", "Optional.", width=.3),
         F("notes", "Notes", "Optional.", width=.7)]),
]

FORMS = {"supplier": ("Supplier interconnect form", SUPPLIER),
         "client": ("Client interconnect form", CLIENT)}
