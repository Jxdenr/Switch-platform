"""Turn a filled-in interconnect form (PDF) into a workbook for Portal > Import data.

    python3 scripts/interconnect/to_import.py FILLED.pdf [OUT.xlsx]

The workbook uses the import template's sheet and column names, so it uploads as it is. What the
import can't take yet (voice IPs, bank details, SMPP number types, API keys...) goes on a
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
    return "supplier" if "svc_numbers" in fields else "client" if "svc_receive" in fields else ""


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


def convert(fields):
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
        o.problems.append("Billing email is empty, so invoices and statements have nowhere to go.")
    acc = f"Accounts > {company}"

    # ---------- the company ----------
    notes = [g("notes")]
    if g("wanted"):
        notes.append("Numbers they'd like: " + g("wanted"))
    address = ", ".join(x for x in (g("address1"), g("address2"), g("address3")) if x)
    o.add("Suppliers and clients", company_name=company, type="Supplier" if kind == "supplier" else "Client",
          currency=code_of(g("currency")), payment_terms=code_of(g("payment_terms")),
          billing_email=g("billing_email"), contact_name=g("main_name"), contact_email=g("main_email"),
          contact_phone=g("main_phone"), address=address[:120], postcode=g("postcode"), country=g("country"),
          billing_time_zone=g("billing_time_zone"), notes="\n".join(n for n in notes if n))
    o.hand(f"{acc} > Details > Contacts (main contact)", "WhatsApp / Telegram",
           " / ".join(x for x in (g("main_whatsapp"), g("main_telegram")) if x))
    noc = [g(f"noc_{k}") for k in ("name", "email", "phone", "whatsapp", "telegram")]
    o.hand(f"{acc} > Details > Contacts > Add", "Technical contact (NOC): name, email, phone, WhatsApp, Telegram",
           " | ".join(x for x in noc if x))
    bank = [("Bank", g("bank_name")), ("Account name", g("bank_account_name")), ("IBAN", g("bank_iban")),
            ("SWIFT", g("bank_swift")), ("Account number", g("bank_account_number")),
            ("Sort code", g("bank_sort_code"))]
    o.hand(f"{acc} > Details > Bank accounts > Add", "Bank details",
           " | ".join(f"{k}: {v}" for k, v in bank if v))
    o.hand(f"{acc} > Settings > Notification URL", "Alerts web address", g("alert_url"))

    def smpp_login(suffix, role, title, ips):
        user, pw = login_name(company, suffix), new_password()
        o.add("SMPP logins to us", company=company, login_name=user, password=pw, what_it_s_for=role, name=title,
              allowed_ips=ips)
        o.hand("Send to them", f"Their SMPP login ({title})",
               f"Host {spec.OUR_IP}, port {spec.SMPP_PORT}, System ID {user}, password {pw}, transceiver")
        if not ips:
            o.problems.append(f"{title}: no IP addresses given, so the login accepts connections from anywhere. "
                              "Ask for their IPs.")
        return user

    def their_server(prefix, use, name):
        host, port = g(f"{prefix}_host"), g(f"{prefix}_port") or "2775"
        if not host:
            o.problems.append(f"{name}: ticked, but their server address is empty.")
            return False
        uid, pw = g(f"{prefix}_system_id"), g(f"{prefix}_password")
        if not uid:
            o.problems.append(f"{name}: the System ID they made for us is empty.")
        if len(uid) > 15:
            o.problems.append(f"{name}: System ID “{uid}” is over 15 characters, which SMPP doesn't allow.")
        if not pw:
            o.problems.append(f"{name}: no password in the form. They may have sent it separately: add it before "
                              "importing, or the row is refused.")
        elif len(pw) > 8:
            o.problems.append(f"{name}: password is over 8 characters (SMPP's limit). Ask them for a shorter one.")
        mode = "Transmitter + receiver" if g(f"{prefix}_bind").startswith("Transmitter") else "Transceiver"
        o.add("Connections we make", company=company, host___ip=host, port=port, login_name=uid, password=pw,
              used_for=use, name=f"{company} {name}"[:80], connection_type=mode,
              system_type=g(f"{prefix}_system_type"), max_messages_per_second=g(f"{prefix}_tps"))
        return True

    if kind == "supplier":
        ticked = [s for s in ("svc_numbers", "svc_voice", "svc_termination") if g(s)]
        if not ticked:
            o.problems.append("Nothing is ticked in section 4, so it isn't clear what they'll do with us.")
        if g("svc_numbers"):
            method = g("in_method")
            if method.startswith("We connect"):
                if their_server("smsc", "Numbers (they send us SMS)", "SMSC"):
                    o.hand(f"{acc} > SMS > SMSC > {company} SMSC", "Sender / recipient number type (TON)",
                           " / ".join(x or "Automatic" for x in (g("smsc_src_ton"), g("smsc_dst_ton")))
                           if code_of(g("smsc_src_ton")) or code_of(g("smsc_dst_ton")) else "")
            elif "HTTP" in method:
                o.hand(f"{acc} > SMS > HTTP user > Add", "HTTP user (we make the API key; send it to them). "
                       "Allowed IPs:", g("in_ips") or "(none given)")
            else:
                smpp_login("in", "Sends us SMS", f"{company} SMPP"[:80], g("in_ips"))
            ranges = 0
            for n in range(1, 7):
                country, net = g(f"range{n}_country"), g(f"range{n}_network")
                sms, call = g(f"range{n}_sms_price"), g(f"range{n}_call_price")
                if not (country or sms or call):
                    continue
                ranges += 1
                if not country:
                    o.problems.append(f"Number range line {n}: prices given but no country.")
                    continue
                if not (sms or call):
                    o.problems.append(f"Number range line {n} ({country}): no price. Rate in is needed.")
                used = "SMS & voice" if sms and call else "Voice" if call else "SMS"
                o.add("Billing groups", supplier=company, billing_group_name=f"{country} {net}".strip()[:60] + f" {n}",
                      country=country, rate_in=sms or call, rate_out="", used_for=used,
                      currency=code_of(g("currency")), payment_terms=code_of(g("payment_terms")), network=net,
                      voice_rate_in=call if sms and call else "")
            if not ranges:
                o.problems.append("They give us numbers but section 6 (number ranges) is empty.")
            o.hand("Import data > Numbers sheet", "Their number list (separate file)",
                   "Billing group name for each line is the country, network and line number shown on the "
                   "Billing groups sheet, e.g. “United Kingdom Vodafone 1”.")
        if g("svc_voice"):
            ips = [g(f"voice_ip{i}") for i in range(1, 5) if g(f"voice_ip{i}")]
            if not ips:
                o.problems.append("They send calls but gave no call IP addresses.")
            match = "Caller's number (A-number)" if "caller" in g("voice_match").lower() else "Number dialled (B-number)"
            for i, ip in enumerate(ips, 1):
                o.hand(f"{acc} > Voice > Origination IP > Add", f"Call IP {i}, match calls by {match}", ip)
        if g("svc_termination"):
            if their_server("vendor", "Outbound SMS (vendor)", "vendor bind"):
                o.hand(f"{acc} > Wholesale > Vendor bind > More options", "Messages in flight",
                       g("vendor_window") if g("vendor_window") not in ("", "10") else "")
                for k, what in (("vendor_src_ton", "Sender number type (TON)"),
                                ("vendor_src_npi", "Sender number plan (NPI)")):
                    o.hand(f"{acc} > Wholesale > Vendor bind > More options", what,
                           g(k) if code_of(g(k)) else "")
                o.hand(f"{acc} > Wholesale > Vendor", "Type of route", g("vendor_route_type"))
                o.hand("Import data > Outbound SMS prices sheet", "Their price list (separate file)",
                       "Sell or buy = Buy (we pay the vendor)")
    else:
        ticked = [s for s in ("svc_receive", "svc_calls", "svc_send") if g(s)]
        if not ticked:
            o.problems.append("Nothing is ticked in section 4, so it isn't clear what they'll do with us.")
        if g("svc_receive"):
            if "web address" in g("out_method").lower():
                if not g("http_url"):
                    o.problems.append("They want SMS sent to a web address, but the web address is empty.")
                else:
                    o.add("Web addresses for SMS", company=company, web_address=g("http_url"),
                          method=g("http_method") or "POST", name=f"{company} web"[:80],
                          recipient_field=g("http_to"), sender_field=g("http_from"), message_field=g("http_message"))
                    if g("http_uuid") not in ("", "uuid"):
                        o.hand(f"{acc} > SMS > HTTP endpoint", "Name for the message ID", g("http_uuid"))
            else:
                smpp_login("rx", "Receives SMS from us", f"{company} SMPP"[:80], g("recv_ips"))
            o.hand("Numbers > Allocate", "Numbers they'd like", g("wanted"))
        if g("svc_calls"):
            ips = [g(f"term_ip{i}") for i in range(1, 4) if g(f"term_ip{i}")]
            if not ips:
                o.problems.append("They receive calls but gave no address to send calls to.")
            for i, ip in enumerate(ips, 1):
                o.hand(f"{acc} > Voice > Termination IP > Add", f"Order {i}", ip)
        if g("svc_send"):
            tps = g("send_tps") or "20"
            if "HTTP" in g("send_method"):
                o.hand(f"{acc} > Wholesale > Wholesale HTTP key > Add", "API key (made for you; send it to them). "
                       "Allowed IPs / max per second / receipt address",
                       f"{g('send_ips') or '(no IPs given)'} / {tps} / {g('send_dlr_url') or 'none'}")
            else:
                user = smpp_login("tx", "Outbound SMS customer", f"{company} outbound"[:80], g("send_ips"))
                o.hand(f"{acc} > Wholesale > SMPP {user}", "Max messages per second", tps if tps != "20" else "")
            o.hand(f"{acc} > Wholesale > Customer settings", "Allowed sender names", g("send_senders"))
            o.hand("Send to them", "Our prices", "Send them our sell rates; enter the agreed ones on the "
                   "Outbound SMS prices sheet (Sell).")
    return o


def main(argv=None):
    argv = argv or sys.argv[1:]
    if not argv:
        raise SystemExit(__doc__)
    src = pathlib.Path(argv[0])
    dst = pathlib.Path(argv[1]) if len(argv) > 1 else src.with_name(src.stem + "-import.xlsx")
    o = convert(read_fields(src))
    o.save(dst)
    for p in o.problems:
        print("CHECK:", p)
    print(dst)


if __name__ == "__main__":
    main()
