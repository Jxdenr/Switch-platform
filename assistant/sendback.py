"""Matching a Supplier's request for a send-back code, for AI help and the Claude connector.

A Supplier that sends us traffic for numbers that aren't ours wants a refusal code their system reads the
way they expect (usually "try your next route"). Their screens show their own words for our codes ("Route
failed", "Undelivered"...), and we can't see those screens. So we don't detect anything: we read what they
ASK for (a pasted email, a screenshot's text: "ESME_RSUBMITFAIL", "SMS-69", "0x45", "SIP 503"), work out
which exact code that is, show what we've really been answering them, and prepare the change for a person
to confirm. See crm.Account.send_back_* and sms/refusals.py.

The traps this handles:
* a bare number is ambiguous: "69" is 69 counted in decimal (0x45, ESME_RSUBMITFAIL) or 0x69 written in
  hex. Many Supplier screens print the decimal value ("SMS-69"), SMPP tools print hex. When the request also
  names the code (ESME_...), we pick the reading that matches the name.
* "503" on SMS can be sent as 0x1F7 (503 in decimal) or 0x503 (503 written in hex); both exist.
* words like "Route failed" are the Supplier's own labels, not SMPP standard names, so they only give a
  guess, said as such.
"""
import re
from datetime import timedelta

from django.utils import timezone

from core.codes import SMPP, smpp_info

from .tools import ToolError

NAMES = {name: value for value, (name, *_rest) in SMPP.items()}

# Words Supplier screens use that aren't standard names: (words, SMPP codes they most often mean, why).
# Only a guess; told to the person as one.
PHRASES = [
    (("route failed", "routing failed", "no route", "route fail"), [0x0B, 0x45],
     "Supplier screens often show 0x0B (and some 0x45) as \"Route failed\". MMD's showed 0x0B that way."),
    (("undelivered", "undeliverable"), [0x1F7],
     "\"Undelivered\" is how some screens show 503 (0x1F7). It usually means they DON'T want this one."),
    (("invalid destination", "invalid number", "bad destination", "invalid dest"), [0x0B], ""),
    (("submit failed", "submit fail", "submitfail"), [0x45], ""),
    (("throttl", "slow down"), [0x58], "Throttled makes most systems resend to us later instead of moving on."),
    (("system error",), [0x08], ""),
    (("queue full",), [0x14], ""),
]


def smpp_label(n):
    name, title, *_ = smpp_info(n)
    return f"0x{n:02X} {title} ({name})" if name.startswith("ESME") else f"0x{n:X} ({title})"


def smpp_reading(n, how):
    name, title, meaning, kind = smpp_info(n)
    return {"family": "SMPP", "value": f"0x{n:02X}", "decimal": n, "name": name if name.startswith("ESME") else "",
            "label": smpp_label(n), "read_as": how, "meaning": meaning,
            "use": {"smpp": f"0x{n:02X}"}}


def read_request(text):
    """What codes a Supplier's words could mean. Returns {"readings": [...], "notes": [...]}."""
    t = (text or "").strip()
    low = t.lower()
    readings, notes, seen = [], [], set()

    def add(r):
        key = (r["family"], r["value"])
        if key not in seen:
            seen.add(key)
            readings.append(r)

    names = {m.upper() for m in re.findall(r"\bESME_R?\w+", t, re.I)}
    named = {NAMES[n] for n in names if n in NAMES}
    for n in names - set(NAMES):
        notes.append(f"{n} isn't an SMPP standard name; check the spelling with them.")

    want_sip = bool(re.search(r"\b(sip|call|calls|voice)\b", low))
    want_http = bool(re.search(r"\bhttp\b", low))

    # Hex written as such: 0x45, 0x0000000B.
    for h in re.findall(r"\b0x([0-9a-f]{1,8})\b", low):
        n = int(h, 16)
        if n:
            add(smpp_reading(n, f"0x{h} written in hex"))
    # Bare numbers: SMS-69, "error 69", "503". Skip the ones that were part of a 0x... value.
    rest = re.sub(r"\b0x[0-9a-f]{1,8}\b", " ", low)
    for d in re.findall(r"(?<![\w.])(\d{1,4})(?![\w.])", rest.replace("-", " ")):
        n = int(d)
        if want_sip and 100 <= n <= 699:
            add({"family": "SIP", "value": str(n), "label": f"SIP {n}", "read_as": f"{d} as a SIP response",
                 "use": {"sip": n}})
        if want_http and 100 <= n <= 599:
            add({"family": "HTTP", "value": str(n), "label": f"HTTP {n}", "read_as": f"{d} as an HTTP status",
                 "use": {"http": n}})
        if not n:
            continue
        dec = smpp_reading(n, f"{d} counted in decimal = 0x{n:02X}")
        hexn = int(d, 16)
        hx = smpp_reading(hexn, f"{d} written in hex = 0x{hexn:02X}")
        if named:
            for r in (dec, hx):
                if r["decimal"] in named:
                    r["matches_name"] = True
                    add(r)
            if not any(r["decimal"] in named for r in (dec, hx)):
                notes.append(f"{d} doesn't match {', '.join(sorted(names & set(NAMES)))} read either way "
                             "(decimal or hex): ask them which one they mean.")
        else:
            add(dec)
            if hexn != n:
                add(hx)
                notes.append(f"\"{d}\" alone could be {dec['label']} (decimal) or {hx['label']} (hex). Many Supplier "
                             "screens print SMPP codes in decimal; SMPP tools print hex. If they named the code "
                             "(ESME_...), go with that.")
    for n in sorted(named):
        r = smpp_reading(n, f"named {SMPP[n][0]}")
        r["matches_name"] = True
        add(r)
    for words, codes, why in PHRASES:
        if any(w in low for w in words):
            for n in codes:
                r = smpp_reading(n, f"guess from the words \"{next(w for w in words if w in low)}\"")
                r["guess"] = True
                add(r)
            notes.append(("Their screen's words are their own labels, not a standard name, so this is a guess. "
                          + why).strip())
    if not readings:
        notes.append("No code found in that. Ask them for the exact code (e.g. 0x0B, ESME_RINVDSTADR, or the "
                     "number their system shows).")
    # Best first: named codes, then exact hex, then the rest; guesses last.
    readings.sort(key=lambda r: (not r.get("matches_name"), bool(r.get("guess"))))
    return {"readings": readings, "notes": notes}


def current(account):
    from sms.refusals import smpp_code
    n = int(smpp_code(account).partition(":")[2], 16)
    return {"smpp": smpp_label(n) + (" (written in hex 0x503)" if account.send_back_smpp == "0x503" else ""),
            "smpp_value": f"0x{n:02X}",
            "http": account.get_send_back_http_display(), "sip": account.get_send_back_sip_display(),
            "also_our_numbers_we_cant_deliver": account.send_back_undeliverable,
            "keeps_a_record_of_each": account.record_sent_back}


def recent(account, days=30):
    """What we actually answered them, from the counts kept for every refusal (sms.SentBack)."""
    from django.db.models import Max, Min, Sum

    from core.codes import explain
    from sms.models import SentBack
    from sms.refusals import flush
    flush()
    since = timezone.now().date() - timedelta(days=days)
    rows = (SentBack.objects.filter(supplier=account, day__gte=since).values("channel", "code")
            .annotate(n=Sum("count"), last=Max("day"), first=Min("day")).order_by("-n"))
    out = []
    for r in rows:
        c = explain(r["code"])
        out.append({"what": "SMS" if r["channel"] == "sms" else "calls", "code": r["code"], "label": c.label,
                    "name": c.name, "count": r["n"], "first_day": str(r["first"]), "last_day": str(r["last"])})
    return out


def check(account, asked_for="", days=30):
    out = {"supplier": account.title, "supplier_id": account.pk, "now_set_to": current(account),
           "sent_back_last_days": days, "what_we_actually_sent": recent(account, days)}
    if asked_for:
        out["their_request_could_mean"] = read_request(asked_for)
    out["honesty"] = ("We can't see the Supplier's screen. Match the code they ask for; don't claim to have detected "
                      "what their system shows. If their words are ambiguous, ask them for the exact code.")
    out["watch_for"] = ("A Supplier's screen can relabel our codes: MMD's showed our 0x0B as \"Route failed / SMS-69 "
                        "ESME_RSUBMITFAIL\". If their words describe what they SAW for a code in what_we_actually_sent "
                        "(not what they want), the code that produced it is the answer, not the reading of the words.")
    out["next"] = ("To change it: prepare_change kind set_send_back with id = supplier_id and smpp (hex like 0x45 "
                   "or an ESME_ name), http and/or sip. Show the before/after and wait for the person's yes.")
    return out


# --- Turning a requested value into the settings ----------------------------------------------

def parse_smpp(value):
    """'0x45', 'ESME_RSUBMITFAIL', 'esme_rinvdstadr' -> int. Decimal isn't accepted on its own (69 or 0x69?)."""
    v = str(value or "").strip()
    if v.upper() in NAMES:
        return NAMES[v.upper()]
    m = re.fullmatch(r"(?i)(?:smpp:)?0x([0-9a-f]{1,8})", v)
    if m:
        n = int(m.group(1), 16)
        if 0 < n <= 0xFFFFFFFF:
            return n
        raise ToolError("0x0 means accepted, so it can't be a send-back code.")
    if v.isdigit():
        n = int(v)
        raise ToolError(f"\"{v}\" is ambiguous: as decimal it's 0x{n:02X} ({smpp_info(n)[0]}), as hex it's "
                        f"0x{int(v, 16):02X} ({smpp_info(int(v, 16))[0]}). Pass it as 0x... or the ESME_ name.")
    raise ToolError("smpp must be a hex code like 0x0B or 0x45, or an SMPP name like ESME_RSUBMITFAIL.")


def smpp_fields(value):
    """{send_back_smpp, send_back_smpp_custom} for an SMPP code. The list's own options are used when they fit."""
    n = parse_smpp(value)
    from crm.models import Account
    for key, _ in Account.SMPP_SEND_BACK:
        if key not in ("custom", "0x503") and int(key, 16) == n:
            return {"send_back_smpp": key, "send_back_smpp_custom": ""}
    if n == 0x503:
        return {"send_back_smpp": "0x503", "send_back_smpp_custom": ""}
    return {"send_back_smpp": "custom", "send_back_smpp_custom": f"0x{n:02X}"}
