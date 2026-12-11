"""Turn a filled-in interconnect form (PDF) into a workbook for Portal > Import data.

    python3 scripts/interconnect/to_import.py FILLED.docx|FILLED.pdf [OUT.xlsx] [--vendor] [--outbound]

--vendor: a supplier's bind is for our outbound SMS. --outbound: a client sends us SMS to deliver.

The workbook uses the import template's sheet and column names, so it uploads as it is. What the
import can't take yet (the technical contact, TPS) goes on a
"Set up by hand" sheet, with where to enter each one. Logins we make for them (SMPP user names and
passwords) are on that sheet too, ready to send.

Problems in the form (missing company name, a password over 8 characters...) are printed and listed
on a "Check first" sheet. Nothing is guessed silently.
"""
import pathlib
import re
import secrets
import string
import sys

import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill
from pypdf import PdfReader

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import spec  # noqa: E402

PICKED = ("choose...",)


def read_fields(path):
    out = {}
    for name, f in (PdfReader(str(path)).get_fields() or {}).items():
        v = f.get("/V")
        v = "" if v is None else str(v)
        if f.get("/FT") == "/Btn":
            v = "Yes" if v not in ("", "/Off", "Off") else ""
        v = v.strip()
        out[name] = "" if v.lower() in PICKED else v
    return out


def which_form(fields):
    return "supplier" if "smsc_host" in fields else "client" if "recv_ips" in fields else ""


def code_of(choice):
    """'GBP - UK Pound' -> 'GBP'; '30/45: invoiced monthly...' -> '30/45'; 'International ... (1)' -> '1'."""
    if not choice:
        return ""
    if choice.lower().startswith("automatic"):
        return ""
    m = re.search(r"\((\d+)\)$", choice)
    if m:
        return m.group(1)
    return re.split(r" - |:", choice, 1)[0].strip()


def login_name(company, suffix):
    base = re.sub(r"[^a-z0-9]", "", company.lower())[:12 - len(suffix)] or "client"
    return base + suffix


def new_password():
    abc = string.ascii_letters + string.digits
    return "".join(secrets.choice(abc) for _ in range(8))


class Out:
    SHEETS = {
        "Suppliers and clients": ["Company name", "Type", "Currency", "Payment terms", "Billing email",
                                  "Contact name", "Contact email", "Contact phone", "Address", "Postcode",
                                  "Country", "Billing time zone", "Notes"],
        "SMPP logins to us": ["Company", "Login name", "Password", "What it's for", "Name", "Allowed IPs"],
        "Connections we make": ["Company", "Host / IP", "Port", "Login name", "Password", "Used for", "Name",
                                "Connection type", "System type", "Max messages per second"],
        "Web addresses for SMS": ["Company", "Web address", "Method", "Name", "Recipient field", "Sender field",
                                  "Message field"],
        "Billing groups": ["Supplier", "Billing group name", "Country", "Rate in", "Rate out", "Used for",
                           "Currency", "Payment terms", "Network", "Voice rate in"],
    }

    def __init__(self):
        self.rows = {k: [] for k in self.SHEETS}
        self.by_hand = []   # (where in the portal, what, value)
        self.problems = []

    def add(self, sheet, **cols):
        self.rows[sheet].append([cols.get(re.sub(r"\W", "_", c.lower()), "") for c in self.SHEETS[sheet]])

    def hand(self, where, what, value):
        if str(value).strip():
            self.by_hand.append((where, what, value))

    def save(self, path):
        wb = openpyxl.Workbook()
        wb.remove(wb.active)
        bold, fill = Font(bold=True), PatternFill("solid", fgColor="E8EEF4")
        wrap = Alignment(wrap_text=True, vertical="top")

        def sheet(name, head, rows, widths=None):
            ws = wb.create_sheet(name)
            ws.append(head)
            for c in ws[1]:
                c.font, c.fill = bold, fill
            for r in rows:
                ws.append(list(r))
            for i, _ in enumerate(head):
                col = ws.cell(1, i + 1).column_letter
                ws.column_dimensions[col].width = (widths or {}).get(i, 22)
                for cell in ws[col][1:]:
                    cell.number_format = "@"
                    cell.alignment = wrap
            ws.freeze_panes = "A2"

        if self.problems:
            sheet("Check first", ["Problem in the returned form"], [[p] for p in self.problems], {0: 110})
        for name, head in self.SHEETS.items():
            if self.rows[name]:
                sheet(name, head, self.rows[name])
        sheet("Set up by hand", ["Where in the portal", "What", "Value"], self.by_hand, {0: 40, 1: 34, 2: 60})
        wb.save(path)


def convert(fields, vendor=False, outbound=False):
    """vendor: a supplier's bind carries our outbound SMS (not SMS for our numbers).
    outbound: a client's login sends us SMS to deliver (not receives SMS on our numbers)."""
    kind = which_form(fields)
    if not kind:
        raise SystemExit("This isn't one of our interconnect forms (no form fields found).")
    g = fields.get
    o = Out()
    company = g("company_name")
    if not company:
        o.problems.append("Company name is empty. Ask them for it: every other sheet points to the company by name.")
        company = "UNNAMED COMPANY"
    if not g("billing_email"):
        o.problems.append("Billing contact email is empty, so invoices and statements have nowhere to go.")
    acc = f"Accounts > {company}"
    o.add("Suppliers and clients", company_name=company, type="Supplier" if kind == "supplier" else "Client",
          billing_email=g("billing_email"), contact_name=g("billing_name"), contact_email=g("billing_email"),
          contact_phone=g("billing_phone"), notes=g("notes"))
    o.hand(f"{acc} > Details > Contacts > Add", "Technical contact (NOC)",
           " | ".join(x for x in (g("noc_name"), g("noc_email"), g("noc_phone")) if x))

    if kind == "supplier":
        name = "vendor bind" if vendor else "SMSC"
        host = g("smsc_host")
        uid, pw = g("smsc_system_id"), g("smsc_password")
        if not host:
            o.problems.append("Their server IP / host is empty.")
        if not g("smsc_port"):
            o.problems.append("Their SMPP port is empty.")
        if not uid:
            o.problems.append("The System ID they made for us is empty.")
        elif len(uid) > 15:
            o.problems.append(f"System ID “{uid}” is over 15 characters, which SMPP doesn't allow.")
        if not pw:
            o.problems.append("No password in the form. Add it before importing, or the row is refused.")
        elif len(pw) > 8:
            o.problems.append("Password is over 8 characters (SMPP's limit). Ask them for a shorter one.")
        o.add("Connections we make", company=company, host___ip=host, port=g("smsc_port"),
              login_name=uid, password=pw, used_for="Outbound SMS (vendor)" if vendor else "Numbers (they send us SMS)",
              name=f"{company} {name}"[:80],
              connection_type="Transmitter + receiver" if g("smsc_bind").startswith("Transmitter") else "Transceiver",
              system_type=g("smsc_system_type"), max_messages_per_second=g("smsc_tps") if vendor else "")
        if not vendor:
            o.hand(f"{acc} > SMS > SMSC", "Max TPS they allow", g("smsc_tps"))
        for i, ip in enumerate([x.strip() for x in re.split(r"[,\s]+", g("voice_ips")) if x.strip()], 1):
            o.hand(f"{acc} > Voice > Origination IP > Add", f"Call IP {i}", ip)
    else:
        ips = g("recv_ips")
        user, pw = g("client_system_id"), g("client_password")
        if len(user) > 15:
            o.problems.append(f"The System ID they chose, “{user}”, is over 15 characters. Pick a shorter one.")
        if len(pw) > 8:
            o.problems.append("The password they chose is over 8 characters (SMPP's limit). Pick a shorter one.")
        if not user:
            user = login_name(company, "tx" if outbound else "rx")
        if not pw:
            pw = new_password()
        o.add("SMPP logins to us", company=company, login_name=user, password=pw,
              what_it_s_for="Outbound SMS customer" if outbound else "Receives SMS from us",
              name=f"{company} SMPP"[:80], allowed_ips=ips)
        o.hand("Send to them", "Their SMPP login",
               f"Host {spec.OUR_IP}, port {spec.SMPP_PORT}, System ID {user}, password {pw}, transceiver")
        if not ips:
            o.problems.append("No IP addresses given, so the login accepts connections from anywhere. Ask for their IPs.")
        if outbound:
            o.hand(f"{acc} > Wholesale > SMPP {user}", "Max messages per second", g("send_tps"))
        port = g("term_port")
        for i, host in enumerate([g("term_ip1"), g("term_ip2")], 1):
            if host:
                target = f"{host}:{port}" if port and port != "5060" and ":" not in host else host
                o.hand(f"{acc} > Voice > Termination IP > Add", f"Order {i}", target)
    return o


def main(argv=None):
    argv = argv or sys.argv[1:]
    if not argv:
        raise SystemExit(__doc__)
    flags = {a for a in argv if a.startswith("--")}
    argv = [a for a in argv if not a.startswith("--")]
    src = pathlib.Path(argv[0])
    dst = pathlib.Path(argv[1]) if len(argv) > 1 else src.with_name(src.stem + "-import.xlsx")
    if src.suffix.lower() == ".docx":
        from make_docx import read_docx
        fields = read_docx(src)
    else:
        fields = read_fields(src)
    o = convert(fields, vendor="--vendor" in flags, outbound="--outbound" in flags)
    o.save(dst)
    for p in o.problems:
        print("CHECK:", p)
    print(dst)


if __name__ == "__main__":
    main()
