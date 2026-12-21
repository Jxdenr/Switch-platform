"""Compare someone else's file (a bill, CDRs, an old platform's records) with our own records.

Both sides are cut to the same period in the same time zone (the file's), then compared by country,
by day and, when the file names companies, by company: how many, minutes and money. When the file has
phone numbers and times, single records are matched too, so the ones on only one side can be listed.

Nothing here changes any record. It only reads.
"""
import re
import zoneinfo
from collections import defaultdict
from datetime import date, datetime, time, timedelta, timezone as dt_tz
from decimal import Decimal, InvalidOperation

from django.db.models import Count, F, Q, Sum
from django.db.models.functions import Coalesce, TruncDate

from core.models import Country
from .fields import norm
from .models import Reconciliation as R

ZERO = Decimal(0)
SMALL = Decimal("0.01")  # within 1%: a "small difference" (rounding, a few records across midnight)
MAX_RECORDS = 300_000    # per side, for matching single records; above this only totals are compared
SAMPLE = 200             # records listed on the page for each "only on one side" list
UNKNOWN = "Country not known"


# ---------- reading values ----------

_MONEY_JUNK = re.compile(r"[\s£$€¥₹]|[A-Za-z]{3}$|^[A-Za-z]{3}")


def to_decimal(v):
    """'1,234.50', '1.234,50', 'GBP 0.005', '(12.00)' -> Decimal, or None if it isn't a number."""
    s = str(v or "").strip()
    if not s:
        return None
    neg = s.startswith("(") and s.endswith(")")
    s = _MONEY_JUNK.sub("", s.strip("()")).replace(" ", "")
    if "," in s and "." in s:
        s = s.replace(",", "") if s.rfind(".") > s.rfind(",") else s.replace(".", "").replace(",", ".")
    elif "," in s:
        tail = s.rsplit(",", 1)[1]
        s = s.replace(",", "") if len(tail) == 3 and s.count(",") >= 1 and not s.startswith("0,") else s.replace(",", ".")
    try:
        d = Decimal(s)
    except InvalidOperation:
        return None
    return -d if neg else d


def to_seconds(v):
    """'83', '83.4', '0:01:23', '01:23' -> seconds."""
    s = str(v or "").strip()
    if ":" in s:
        parts = s.split(":")
        try:
            nums = [float(p) for p in parts]
        except ValueError:
            return None
        while len(nums) < 3:
            nums.insert(0, 0)
        return Decimal(str(nums[-3] * 3600 + nums[-2] * 60 + nums[-1]))
    return to_decimal(s)


def to_minutes(v):
    s = str(v or "").strip()
    if ":" in s:  # 1:23 = 1 minute 23 seconds
        secs = to_seconds("0:" + s if s.count(":") == 1 else s)
        return None if secs is None else secs / 60
    return to_decimal(s)


_DMY = re.compile(r"^(\d{1,4})[-/.](\d{1,2})[-/.](\d{1,4})(?:[ T,]+(\d{1,2}):(\d{2})(?::(\d{2}))?(?:[.,]\d+)?\s*([AaPp][Mm])?)?"
                  r"\s*(Z|[+-]\d{2}:?\d{2})?$")
_COMPACT = re.compile(r"^(\d{4})(\d{2})(\d{2})(?:[ T]?(\d{2})(\d{2})(\d{2})?)?$")


def date_order(values):
    """How a column writes dates like 03/04/2026: 'dmy' (3 April) or 'mdy' (4 March). Decided from the
    rows where it can only be one; day first when nothing tells (how most carriers outside the US write it)."""
    dmy = mdy = 0
    for v in values[:5000]:
        m = _DMY.match(str(v).strip())
        if not m or len(m.group(1)) == 4:
            continue
        a, b = int(m.group(1)), int(m.group(2))
        if a > 12 >= b:
            dmy += 1
        elif b > 12 >= a:
            mdy += 1
    return "mdy" if mdy > dmy else "dmy"


def to_datetime(v, zone, order="dmy"):
    """A date or date-time in the file -> an aware datetime. Times without a zone are read in `zone`."""
    s = str(v or "").strip()
    if not s:
        return None
    if re.fullmatch(r"\d{10}(\d{3})?(\.\d+)?", s) and not _COMPACT.match(s):  # Unix time (seconds or ms)
        n = float(s)
        return datetime.fromtimestamp(n / 1000 if n > 1e11 else n, tz=dt_tz.utc)
    if re.fullmatch(r"\d{5}(\.\d+)?", s):  # Excel serial day number
        n = float(s)
        if 20000 < n < 80000:
            return (datetime(1899, 12, 30) + timedelta(days=n)).replace(microsecond=0, tzinfo=zone)
    try:
        d = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=zone)
    except ValueError:
        pass
    m = _COMPACT.match(s)
    if m:
        y, mo, dd, hh, mi, ss = (int(x) if x else 0 for x in m.groups())
        try:
            return datetime(y, mo, dd, hh, mi, ss, tzinfo=zone)
        except ValueError:
            return None
    m = _DMY.match(s)
    if not m:
        return None
    a, b, c, hh, mi, ss, ampm, off = m.groups()
    if len(a) == 4:
        y, mo, dd = int(a), int(b), int(c)
    else:
        y = int(c) + (2000 if len(c) == 2 else 0)
        dd, mo = (int(a), int(b)) if order == "dmy" else (int(b), int(a))
    hh, mi, ss = int(hh or 0), int(mi or 0), int(ss or 0)
    if ampm:
        hh = hh % 12 + (12 if ampm.lower() == "pm" else 0)
    tz = zone
    if off and off != "Z":
        sign = 1 if off[0] == "+" else -1
        off = off[1:].replace(":", "")
        tz = dt_tz(sign * timedelta(hours=int(off[:2]), minutes=int(off[2:])))
    elif off == "Z":
        tz = dt_tz.utc
    try:
        return datetime(y, mo, dd, hh, mi, ss, tzinfo=tz)
    except ValueError:
        return None


def digits(v):
    """'+44 7700 900123', '0044...', '447700900123' -> '447700900123'."""
    d = re.sub(r"\D", "", str(v or ""))
    return d[2:] if d.startswith("00") else d


def number_key(n):
    """What two records must share to be the same SMS or call: the last 9 digits, so a number written
    nationally (07700 900123) still matches the same number written internationally."""
    return n[-9:]


# ---------- countries ----------

ALIASES = {
    "uk": "GB", "greatbritain": "GB", "britain": "GB", "england": "GB", "scotland": "GB", "wales": "GB",
    "northernireland": "GB", "usa": "US", "us": "US", "unitedstatesofamerica": "US", "america": "US",
    "uae": "AE", "emirates": "AE", "russianfederation": "RU", "southkorea": "KR", "korea": "KR",
    "korearepublicof": "KR", "republicofkorea": "KR", "northkorea": "KP", "vietnam": "VN", "ivorycoast": "CI",
    "cotedivoire": "CI", "drc": "CD", "drcongo": "CD", "congodr": "CD", "congodemocraticrepublic": "CD",
    "democraticrepublicofthecongo": "CD", "congobrazzaville": "CG", "czechia": "CZ", "czech": "CZ",
    "holland": "NL", "thenetherlands": "NL", "turkiye": "TR", "laos": "LA", "macao": "MO", "macau": "MO",
    "burma": "MM", "swaziland": "SZ", "eswatini": "SZ", "caboverde": "CV", "capeverde": "CV",
    "palestine": "PS", "taiwan": "TW", "hongkong": "HK", "ksa": "SA", "saudi": "SA", "bosnia": "BA",
    "trinidad": "TT", "stkitts": "KN", "stlucia": "LC", "stvincent": "VC", "syria": "SY", "iran": "IR",
    "moldova": "MD", "tanzania": "TZ", "venezuela": "VE", "bolivia": "BO", "micronesia": "FM",
}


class Countries:
    """Finds a country from a phone number (longest dialling code) or a name in any common spelling."""

    def __init__(self):
        from wholesale.engine import EXTRA_PREFIXES, _shared_code
        self.by_id = {c.pk: c for c in Country.objects.all()}
        by_code = defaultdict(list)
        for c in self.by_id.values():
            for code in [c.dial_code, *EXTRA_PREFIXES.get(c.iso2, ())] if c.dial_code else []:
                by_code[code].append(c)
        self.prefix = {code: (cs[0] if len(cs) == 1 else _shared_code(cs)) for code, cs in by_code.items()}
        self.longest = max((len(k) for k in self.prefix), default=0)
        iso = {c.iso2.upper(): c for c in self.by_id.values() if c.iso2}
        self.names = {norm(c.name): c for c in self.by_id.values()}
        self.names.update({k: iso[v] for k, v in ALIASES.items() if v in iso})
        self.iso = {k.lower(): c for k, c in iso.items()}
        self.contained = sorted(((k, c) for k, c in self.names.items() if len(k) >= 4), key=lambda x: -len(x[0]))

    def from_number(self, n):
        if len(n) < 7 or n.startswith("0"):
            return None  # national format: the number alone can't say which country
        for i in range(min(len(n), self.longest), 0, -1):
            c = self.prefix.get(n[:i])
            if c:
                return c
        return None

    def from_name(self, text):
        t = str(text or "").strip()
        if not t:
            return None
        if t.lstrip("+").isdigit() and len(t.lstrip("+")) <= 4:
            return self.prefix.get(t.lstrip("+"))
        n = norm(t)
        if n in self.names:
            return self.names[n]
        if len(t) == 2 and t.lower() in self.iso:
            return self.iso[t.lower()]
        words = re.split(r"[^a-z]+", t.lower())
        if words and words[0] in ALIASES and len(words[0]) >= 2:  # "UK Mobile", "USA - Verizon"
            return self.names.get(words[0])
        for k, c in self.contained:  # "United Kingdom - Mobile - Vodafone"
            if k in n:
                return c
        return None


# ---------- our records ----------

def _period(rec):
    zone = zone_of(rec.file_time_zone)
    start = datetime.combine(rec.first_day, time.min, tzinfo=zone)
    end = datetime.combine(rec.last_day + timedelta(days=1), time.min, tzinfo=zone)
    return zone, start, end


def zone_of(name):
    try:
        return zoneinfo.ZoneInfo(name or "UTC")
    except (zoneinfo.ZoneInfoNotFoundError, ValueError):
        return zoneinfo.ZoneInfo("UTC")


def our_queryset(rec, start, end):
    """(queryset, time field, number field, country field, company field, amount field, seconds field)
    for the records that the same bill would cover on our side. Same rules as our invoices and statements."""
    acc = rec.account
    if rec.traffic == R.SMS_IN:
        from sms.models import Message as M
        qs = M.objects.filter(received_at__gte=start, received_at__lt=end)
        if rec.side == R.SUPPLIER:
            qs = qs.filter(number__isnull=False, **({"supplier": acc} if acc else {}))
            return qs, "received_at", "destination", "billing_group__country_id", "supplier_id", "rate_in", None
        qs = qs.exclude(status__in=[M.BLOCKED, M.NO_ROUTE]).filter(**({"client": acc} if acc else {"client__isnull": False}))
        return qs, "received_at", "destination", "billing_group__country_id", "client_id", "rate_out", None
    if rec.traffic == R.SMS_OUT:
        from wholesale.models import OutboundMessage as M
        qs = M.objects.filter(created_at__gte=start, created_at__lt=end, test=False)
        if rec.side == R.SUPPLIER:
            qs = qs.filter(charged__gt=0, **({"customer": acc} if acc else {}))
            return qs, "created_at", "destination", "country_id", "customer_id", "charged", None
        qs = qs.exclude(status__in=[M.REJECTED, M.QUEUED, M.REFUSED]).filter(
            **({"vendor": acc} if acc else {"vendor__isnull": False}))
        return qs, "created_at", "destination", "country_id", "vendor_id", "buy_rate", None
    from voice.models import Call as M
    qs = M.objects.filter(start_stamp__gte=start, start_stamp__lt=end, billable_seconds__gt=0)
    from crm.statements import SUPPLIER_CALLS
    # A call we carried on has no billing group; its country is the number dialled (#119).
    country = Coalesce(F("billing_group__country_id"), F("country_id"))
    if rec.side == R.SUPPLIER:
        qs = qs.filter(SUPPLIER_CALLS, **({"supplier": acc} if acc else {}))
        return qs, "start_stamp", "number_called", country, "supplier_id", "due_in", "billable_seconds"
    qs = qs.filter(**({"client": acc} if acc else {"client__isnull": False}))
    return qs, "start_stamp", "number_called", country, "client_id", "due_out", \
        Coalesce("billable_seconds_out", "billable_seconds")  # the Client's own increment (#258)


def ours(rec, zone, start, end):
    """Our side, grouped by (country id, day, company id): count, seconds, amount."""
    qs, t, _, country, company, amount, secs = our_queryset(rec, start, end)
    agg = {"n": Count("pk"), "amt": Sum(amount)}
    if secs:
        agg["s"] = Sum(secs)
    groups = (qs.order_by().annotate(day=TruncDate(t, tzinfo=zone), ctry=F(country) if isinstance(country, str) else country,
                                          comp=F(company))
              .values("ctry", "day", "comp").annotate(**agg))
    out = []
    for g in groups:
        out.append({"country": g["ctry"], "day": g["day"], "company": g["comp"], "count": g["n"],
                    "seconds": Decimal(g.get("s") or 0), "amount": g["amt"] or ZERO})
    currencies = set()
    if rec.traffic != R.SMS_OUT:
        currencies = set(qs.order_by().values_list("currency", flat=True).distinct()[:5]) - {""}
    else:
        from wholesale.models import wholesale_currency
        from core.tenancy import current_id
        currencies = {wholesale_currency(current_id())}
    return out, sorted(c for c in currencies if c)


def our_records(rec, start, end):
    """Single records for matching: [(time, number, amount, seconds)]. None when there are too many."""
    qs, t, num, _, _, amount, secs = our_queryset(rec, start, end)
    if qs.count() > MAX_RECORDS:
        return None
    fields = [t, num, amount] + ([secs] if secs else [])
    return [(r[0], digits(r[1]), r[2] or ZERO, Decimal(r[3]) if secs else ZERO)
            for r in qs.order_by().values_list(*fields).iterator(chunk_size=5000)]


# ---------- the file's side ----------

TOTAL_WORDS = ("total", "grandtotal", "subtotal", "totals", "sum", "carriedforward", "broughtforward")


def file_rows(rec, zone, start, end, countries):
    """Read every row of the chosen sheet into records. Returns (records, stats)."""
    sheet = rec.current
    col = {k: i for i, k in enumerate(rec.mapping) if k}
    rows = sheet.get("rows", [])

    def get(row, key):
        i = col.get(key)
        return row[i] if i is not None and i < len(row) else ""

    order = date_order([r[col["date"]] for r in rows if col.get("date") is not None and col["date"] < len(r)]) \
        if "date" in col else "dmy"
    stats = {"rows": len(rows), "used": 0, "outside": 0, "totals": 0, "no_date": 0, "bad": defaultdict(int),
             "unanswered": 0, "date_order": order, "currencies": set()}
    voice = rec.traffic == R.VOICE
    out = []
    for row in rows:
        dest_text, num_text = get(row, "destination"), get(row, "number")
        first = norm(next((c for c in row if c), ""))
        if (not num_text and not get(row, "date") and (any(first.startswith(w) for w in TOTAL_WORDS)
                                                         or any(norm(dest_text).startswith(w) for w in TOTAL_WORDS))):
            stats["totals"] += 1
            continue
        when = None
        if "date" in col:
            when = to_datetime(get(row, "date"), zone, order)
            if when is None:
                if get(row, "date"):
                    stats["bad"]["date"] += 1
                stats["no_date"] += 1
            elif not (start <= when < end):
                stats["outside"] += 1
                continue
        if not num_text and re.fullmatch(r"\+?[\d\s()-]{7,}", str(dest_text).strip()):
            num_text, dest_text = dest_text, ""  # a "Destination" column that holds numbers
        number = digits(num_text)
        country = countries.from_number(number) if number else None
        if country is None:
            country = countries.from_name(dest_text)
        label = country.name if country else (f"Not recognised: {str(dest_text).strip()[:60]}" if str(dest_text).strip()
                                              else UNKNOWN)
        count = Decimal(1)
        if "count" in col:
            count = to_decimal(get(row, "count"))
            if count is None:
                if str(get(row, "count")).strip():
                    stats["bad"]["count"] += 1
                count = Decimal(1) if "number" in col else ZERO
        secs = None
        if "seconds" in col:
            secs = to_seconds(get(row, "seconds"))
            if secs is None and str(get(row, "seconds")).strip():
                stats["bad"]["seconds"] += 1
        elif "minutes" in col:
            m = to_minutes(get(row, "minutes"))
            if m is None and str(get(row, "minutes")).strip():
                stats["bad"]["minutes"] += 1
            secs = None if m is None else m * 60
        if voice and "count" not in col and secs is not None and secs <= 0:
            stats["unanswered"] += 1  # a CDR of an unanswered call: no minutes, not on a bill
            continue
        amount = None
        if "amount" in col:
            amount = to_decimal(get(row, "amount"))
            if amount is None and str(get(row, "amount")).strip():
                stats["bad"]["amount"] += 1
        if amount is None and "rate" in col:
            rate = to_decimal(get(row, "rate"))
            if rate is not None:
                amount = rate * ((secs or ZERO) / 60 if voice else count)
        cur = str(get(row, "currency")).strip().upper()
        if cur:
            stats["currencies"].add(cur[:3])
        out.append({"when": when, "number": number, "country": label, "count": count, "seconds": secs or ZERO,
                    "amount": amount or ZERO, "company": str(get(row, "company")).strip(),
                    "id": str(get(row, "record_id")).strip()[:40]})
        stats["used"] += 1
    return out, stats


# ---------- comparing ----------

def state(f, o):
    """same / small / differs for one measure: file figure f against ours o."""
    f, o = Decimal(f or 0), Decimal(o or 0)
    if abs(f - o) < Decimal("0.005"):
        return "same"
    base = max(abs(f), abs(o))
    return "small" if base and abs(f - o) / base <= SMALL else "differs"


def worst(states):
    return "differs" if "differs" in states else "small" if "small" in states else "same"


def _row(key, f, o, measures):
    r = {"key": key}
    states = []
    for m in ("count", "minutes", "amount"):
        fv, ov = f.get(m, ZERO), o.get(m, ZERO)
        r[f"file_{m}"], r[f"our_{m}"], r[f"diff_{m}"] = float(fv), float(ov), float(fv - ov)
        if m in measures:
            states.append(state(fv, ov))
    r["state"] = worst(states)
    return r


def _add(bucket, count, seconds, amount):
    bucket["count"] = bucket.get("count", ZERO) + Decimal(count)
    bucket["minutes"] = bucket.get("minutes", ZERO) + Decimal(seconds) / 60
    bucket["amount"] = bucket.get("amount", ZERO) + Decimal(amount)


def _table(f, o, measures, sort_key=None):
    keys = set(f) | set(o)
    rows = [_row(k, f.get(k, {}), o.get(k, {}), measures) for k in keys]
    if sort_key:
        rows.sort(key=sort_key)
    else:  # biggest money (then count) difference first
        rows.sort(key=lambda r: (-abs(r["diff_amount"]), -abs(r["diff_count"]), str(r["key"])))
    return rows


def match_records(mine, theirs, tolerance):
    """Pair our records with the file's: same number (last 9 digits), times within `tolerance` seconds.
    Returns (pairs, only_file, only_ours) as lists of the records."""
    by_ours, by_file = defaultdict(list), defaultdict(list)
    for r in mine:
        by_ours[number_key(r[1])].append(r)
    for r in theirs:
        by_file[number_key(r["number"])].append(r)
    pairs, only_file, only_ours = [], [], []
    for key in set(by_ours) | set(by_file):
        a = sorted(by_ours.get(key, []), key=lambda r: r[0])
        b = sorted(by_file.get(key, []), key=lambda r: r["when"])
        i = j = 0
        while i < len(a) and j < len(b):
            gap = (b[j]["when"] - a[i][0]).total_seconds()
            if abs(gap) <= tolerance:
                pairs.append((a[i], b[j]))
                i += 1
                j += 1
            elif gap < 0:
                only_file.append(b[j])
                j += 1
            else:
                only_ours.append(a[i])
                i += 1
        only_ours.extend(a[i:])
        only_file.extend(b[j:])
    return pairs, only_file, only_ours


def time_shift(mine, theirs, tolerance):
    """If the file's times look a whole number of hours off ours (the wrong time zone), how many hours."""
    if len(mine) < 20 or len(theirs) < 20:
        return None
    sample = theirs[:2000]
    index = defaultdict(list)
    for r in mine:
        index[number_key(r[1])].append(r[0].timestamp())

    def hits(hours):
        n = 0
        for r in sample:
            t = r["when"].timestamp() - hours * 3600
            if any(abs(t - x) <= tolerance for x in index.get(number_key(r["number"]), ())):
                n += 1
        return n
    base = hits(0)
    best = max(range(-14, 15), key=hits)
    if best and hits(best) > max(2 * base, len(sample) // 2):
        return best
    return None


def run(rec):
    """Build the report for a check."""
    zone, start, end = _period(rec)
    countries = Countries()
    mapped = set(k for k in rec.mapping if k)
    report = {"notes": [], "mapped": sorted(mapped)}
    if not ({"number", "destination", "count", "amount", "date"} & mapped):
        report["needs"] = ("Pick which column holds the phone number or destination, and which holds the amount "
                           "or count, then press Compare again.")
        return report
    theirs, stats = file_rows(rec, zone, start, end, countries)
    mine_groups, currencies = ours(rec, zone, start, end)
    voice = rec.traffic == R.VOICE
    measures = {"count"}
    if voice and ({"seconds", "minutes"} & mapped):
        measures.add("minutes")
    if {"amount", "rate"} & mapped:
        measures.add("amount")

    # by country
    f_c, o_c = defaultdict(dict), defaultdict(dict)
    f_d, o_d = defaultdict(dict), defaultdict(dict)
    for r in theirs:
        _add(f_c[r["country"]], r["count"], r["seconds"], r["amount"])
        if r["when"]:
            _add(f_d[r["when"].astimezone(zone).date().isoformat()], r["count"], r["seconds"], r["amount"])
    for g in mine_groups:
        c = countries.by_id.get(g["country"])
        _add(o_c[c.name if c else UNKNOWN], g["count"], g["seconds"], g["amount"])
        if g["day"]:
            _add(o_d[g["day"].isoformat()], g["count"], g["seconds"], g["amount"])
    f_t, o_t = {}, {}
    for b in f_c.values():
        _add(f_t, b.get("count", 0), b.get("minutes", 0) * 60, b.get("amount", 0))
    for b in o_c.values():
        _add(o_t, b.get("count", 0), b.get("minutes", 0) * 60, b.get("amount", 0))
    report["total"] = _row("Total", f_t, o_t, measures)
    report["countries"] = _table(f_c, o_c, measures)
    report["measures"] = sorted(measures)
    if "date" in mapped and f_d:
        report["days"] = _table(f_d, o_d, measures, sort_key=lambda r: r["key"])

    # by company (old platform files that name the company on each row)
    if "company" in mapped:
        from crm.models import Account
        names = {a.pk: a.title for a in Account.objects.filter(pk__in={g["company"] for g in mine_groups if g["company"]})}
        by_norm = {norm(v): v for v in names.values()}
        f_co, o_co = defaultdict(dict), defaultdict(dict)
        for r in theirs:
            name = by_norm.get(norm(r["company"]), r["company"] or "No company on the row")
            _add(f_co[name], r["count"], r["seconds"], r["amount"])
        for g in mine_groups:
            _add(o_co[names.get(g["company"], "No company")], g["count"], g["seconds"], g["amount"])
        report["companies"] = _table(f_co, o_co, measures)

    # single records
    if {"number", "date"} <= mapped:
        dated = [r for r in theirs if r["when"] and r["number"]]
        mine = our_records(rec, start, end)
        if mine is None:
            report["notes"].append(f"We have more than {MAX_RECORDS:,} records in this period, so single records "
                                   "weren't matched one by one. The totals above still cover everything.")
        elif dated:
            pairs, only_file, only_ours = match_records(mine, dated, rec.tolerance)
            shift = time_shift(mine, dated, rec.tolerance) if len(pairs) < len(dated) / 2 else None
            report["records"] = {
                "matched": len(pairs), "only_file": len(only_file), "only_ours": len(only_ours),
                "only_file_sample": [{"when": r["when"].astimezone(zone).strftime("%Y-%m-%d %H:%M:%S"),
                                      "number": r["number"], "country": r["country"], "amount": float(r["amount"]),
                                      "id": r["id"]} for r in sorted(only_file, key=lambda r: r["when"])[:SAMPLE]],
                "only_ours_sample": [{"when": r[0].astimezone(zone).strftime("%Y-%m-%d %H:%M:%S"),
                                      "number": r[1], "country": (countries.from_number(r[1]) or Country(name=UNKNOWN)).name,
                                      "amount": float(r[2])} for r in sorted(only_ours, key=lambda r: r[0])[:SAMPLE]],
                "shift_hours": shift,
            }
            money_gap = [(b["amount"] - a[2]) for a, b in pairs if "amount" in measures and abs(b["amount"] - a[2]) >= Decimal("0.00001")]
            report["records"]["price_differs"] = len(money_gap)
            report["records"]["price_gap"] = float(sum(money_gap, ZERO))

    # what we did with the file, in words
    n = report["notes"]
    n.insert(0, f"Read {stats['used']:,} of {stats['rows']:,} rows from “{rec.current.get('name')}”.")
    if stats["outside"]:
        n.append(f"{stats['outside']:,} rows are dated outside {rec.first_day:%d %b %Y} to {rec.last_day:%d %b %Y} "
                 "and were left out.")
    if stats["totals"]:
        n.append(f"{stats['totals']:,} total line{'s' if stats['totals'] != 1 else ''} (such as “Total”) "
                 f"{'were' if stats['totals'] != 1 else 'was'} left out, so nothing is counted twice.")
    if stats["unanswered"]:
        n.append(f"{stats['unanswered']:,} calls with no duration were left out: bills only charge answered calls, "
                 "and so do our figures.")
    if "date" in mapped:
        n.append("Dates like 03/04 were read as " + ("month first (4 March)." if stats["date_order"] == "mdy"
                                                      else "day first (3 April)."))
    for what, k in stats["bad"].items():
        label = {"date": "dates", "count": "counts", "seconds": "durations", "minutes": "minutes",
                 "amount": "amounts"}[what]
        n.append(f"{k:,} {label} couldn't be read and were treated as blank.")
    if "count" not in mapped and not ({"number", "date"} & mapped):
        n.append("No “How many” column was picked, so each row counts as one record.")
    if stats["currencies"] and currencies and stats["currencies"] - set(currencies):
        n.append(f"The file's currency ({', '.join(sorted(stats['currencies']))}) isn't the one on our records "
                 f"({', '.join(currencies)}). Amounts are compared as they are, without converting.")
    if len(currencies) > 1:
        n.append(f"Our records here are in more than one currency ({', '.join(currencies)}): money totals add them "
                 "together as they are.")
    report["currency"] = ", ".join(currencies) or (", ".join(sorted(stats["currencies"])) if stats["currencies"] else "")
    report["file_rows"] = stats["used"]
    return report


def unmatched_csv(rec):
    """Every record on only one side, as CSV text, for sending to the other company."""
    import csv
    import io
    zone, start, end = _period(rec)
    countries = Countries()
    theirs, _ = file_rows(rec, zone, start, end, countries)
    dated = [r for r in theirs if r["when"] and r["number"]]
    mine = our_records(rec, start, end) or []
    _, only_file, only_ours = match_records(mine, dated, rec.tolerance)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["Where", "Date and time", "Time zone", "Number", "Country", "Amount", "Their ID"])
    for r in sorted(only_file, key=lambda r: r["when"]):
        w.writerow(["Only in the file", r["when"].astimezone(zone).strftime("%Y-%m-%d %H:%M:%S"), str(zone),
                    r["number"], r["country"], r["amount"], r["id"]])
    for r in sorted(only_ours, key=lambda r: r[0]):
        c = countries.from_number(r[1])
        w.writerow(["Only in our records", r[0].astimezone(zone).strftime("%Y-%m-%d %H:%M:%S"), str(zone),
                    r[1], c.name if c else UNKNOWN, r[2], ""])
    return buf.getvalue()
