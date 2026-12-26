"""Rate cards: the price lists agreed with each Supplier (Money in) and each Client (Money out), one for SMS
(per message) and one for calls (per minute).

A card is a full list of prices per country (or one network in it). Versions: a draft is edited, then
published with the date it starts. The version in use at any moment is the latest published one whose
date has come, so a price change agreed for the 1st just happens on the 1st, and older SMS keep the
price they had. A billing group's own rate is more exact and wins over the card.

Full stream: a Supplier who sends us a whole country's traffic. Registering the country on the card
(with the agreed price) means anything that lands on our numbers there is priced from the first SMS,
even numbers added later to a group with no rate of its own.
"""
from core.csvsafe import csv_writer, safe_xlsx
import re
import time
from datetime import timedelta
from decimal import Decimal, InvalidOperation

from django.db import transaction
from django.db.models import Max, Q
from django.utils import timezone

from core.models import Country
from wholesale.models import Network, NetworkPrefix
from .models import RateCard, RateCardLine

NOTICE_DAYS = 7  # the usual notice a carrier gets before a price goes up
IN, OUT = RateCard.MONEY_IN, RateCard.MONEY_OUT
SMS, VOICE = RateCard.SMS, RateCard.VOICE


def sides(acc):
    """Suppliers pay us (Money in), Clients are paid (Money out). An account can be both."""
    return [s for s, ok in ((IN, acc.is_supplier), (OUT, acc.is_client)) if ok]


def default_currency(acc):
    if acc.currency_id:
        return acc.currency.code
    from wholesale.models import wholesale_currency
    return wholesale_currency()


# ---------- which version is in use ----------

def published(acc, side, channel=SMS):
    return RateCard.objects.filter(account=acc, side=side, channel=channel, status=RateCard.PUBLISHED)


def in_use(acc, side, at=None, channel=SMS):
    at = at or timezone.now()
    return published(acc, side, channel).filter(effective_from__lte=at).order_by("-effective_from", "-version").first()


def upcoming(acc, side, at=None, channel=SMS):
    at = at or timezone.now()
    return list(published(acc, side, channel).filter(effective_from__gt=at).order_by("effective_from", "version"))


def latest(acc, side, channel=SMS):
    """The newest agreement (highest version), whether or not its date has come. Drafts start from it."""
    return published(acc, side, channel).order_by("-version").first()


_cache = {}
CACHE_SECONDS = 30


def clear_cache():
    _cache.clear()


def _prices(account_id, side, at, channel=SMS):
    """{(country_id, network_id): (rate, currency, full_stream)} of the version in use. Cached briefly
    for the live SMS path; looked up fresh for any time other than now."""
    fresh = abs((timezone.now() - at).total_seconds()) < 5
    key = (account_id, side, channel)
    hit = _cache.get(key) if fresh else None
    if hit and hit[0] > time.monotonic():
        return hit[1]
    card = (RateCard.objects.filter(account_id=account_id, side=side, channel=channel, status=RateCard.PUBLISHED,
                                    effective_from__lte=at).order_by("-effective_from", "-version").first())
    prices = {}
    if card:
        for c, n, r, fs in card.lines.filter(rate__isnull=False).values_list("country_id", "network_id", "rate",
                                                                           "full_stream"):
            prices[(c, n)] = (r, card.currency, fs)
    if fresh:
        _cache[key] = (time.monotonic() + CACHE_SECONDS, prices)
    return prices


def price(account_id, side, country_id, number="", at=None, channel=SMS):
    """(rate, currency) from the card in use for this account, or None. A network line beats the country
    line when the number's network is known from the shared prefix list."""
    if not account_id or not country_id:
        return None
    prices = _prices(account_id, side, at or timezone.now(), channel)
    if not prices:
        return None
    if number and any(c == country_id and n for c, n in prices):
        prefixes = [number[:i] for i in range(min(len(number), 15), 0, -1)]
        hit = (NetworkPrefix.objects.filter(prefix__in=prefixes, network__country_id=country_id)
               .order_by("-prefix").values_list("network_id", flat=True).first())
        if hit and (country_id, hit) in prices:
            return prices[(country_id, hit)][:2]
    found = prices.get((country_id, None))
    return found[:2] if found else None


# ---------- drafts ----------

def _baseline(acc, side, channel=SMS):
    card = latest(acc, side, channel)
    if not card:
        return {}
    return {(l.country_id, l.network_id): l.rate for l in card.lines.filter(rate__isnull=False)}


def draft_for(acc, side, user=None, create=True, channel=SMS):
    card = RateCard.objects.filter(account=acc, side=side, channel=channel, status=RateCard.DRAFT).first()
    if card or not create:
        return card
    card = RateCard.objects.create(account=acc, side=side, channel=channel, created_by=user,
                                   currency=default_currency(acc))
    base = latest(acc, side, channel)
    if base:
        card.currency = base.currency or card.currency
        card.save(update_fields=["currency"])
        RateCardLine.objects.bulk_create([
            RateCardLine(card=card, tenant_id=card.tenant_id, country_id=l.country_id, network_id=l.network_id,
                         rate=l.rate, previous_rate=l.rate, change=RateCardLine.SAME, full_stream=l.full_stream)
            for l in base.lines.filter(rate__isnull=False)])
    return card


def classify(line, base):
    prev = base.get((line.country_id, line.network_id))
    line.previous_rate = prev
    if line.rate is None:
        line.change = RateCardLine.REMOVED
    elif prev is None:
        line.change = RateCardLine.NEW
    elif line.rate > prev:
        line.change = RateCardLine.INCREASE
    elif line.rate < prev:
        line.change = RateCardLine.DECREASE
    else:
        line.change = RateCardLine.SAME
    return line


def refresh(card):
    """Compare a draft with the latest published version again (it may have changed since the draft began).
    A price that was in the latest version but isn't on the draft comes back as Removed."""
    base = _baseline(card.account, card.side, card.channel)
    lines = list(card.lines.all())
    have = {(l.country_id, l.network_id) for l in lines}
    drop = []
    for line in lines:
        classify(line, base)
        if line.change == RateCardLine.REMOVED and line.previous_rate is None:
            drop.append(line.pk)
    RateCardLine.objects.filter(pk__in=drop).delete()
    RateCardLine.objects.bulk_update([l for l in lines if l.pk not in drop], ["previous_rate", "change"])
    RateCardLine.objects.bulk_create([
        RateCardLine(card=card, tenant_id=card.tenant_id, country_id=c, network_id=n, rate=None, previous_rate=r,
                     change=RateCardLine.REMOVED)
        for (c, n), r in base.items() if (c, n) not in have])
    return card


def set_line(card, country, network, rate, full_stream=None):
    """Add or change one line on a draft. rate=None removes it."""
    line = card.lines.filter(country=country, network=network).first() or RateCardLine(
        card=card, country=country, network=network)
    line.rate = rate
    if full_stream is not None:
        line.full_stream = full_stream
    classify(line, _baseline(card.account, card.side, card.channel))
    if line.change == RateCardLine.REMOVED and line.previous_rate is None:
        if line.pk:
            line.delete()
        return None
    line.save()
    return line


def counts(card):
    out = {k: 0 for k, _ in RateCardLine.CHANGES}
    for ch in card.lines.values_list("change", flat=True):
        out[ch] += 1
    out["changed"] = out["new"] + out["increase"] + out["decrease"] + out["removed"]
    out["prices"] = out["new"] + out["increase"] + out["decrease"] + out["same"]
    return out


def warnings(card, effective_from=None):
    """Plain-English things to check before publishing."""
    out = []
    when = effective_from or card.effective_from
    ups = card.lines.filter(change=RateCardLine.INCREASE).count()
    if ups and when and when < timezone.now() + timedelta(days=NOTICE_DAYS):
        out.append(f"{ups} price{'s go' if ups > 1 else ' goes'} up with less than {NOTICE_DAYS} days' notice. "
                   f"Carriers usually expect {NOTICE_DAYS} days before an increase, so check they agreed this date.")
    live = card.lines.exclude(change=RateCardLine.REMOVED)
    nets = set(live.filter(network__isnull=False).values_list("country_id", flat=True))
    whole = set(live.filter(network__isnull=True).values_list("country_id", flat=True))
    if nets - whole:
        names = list(Country.objects.filter(pk__in=nets - whole).values_list("name", flat=True)[:5])
        out.append("Only network prices, no whole-country price, for " + ", ".join(names) + ". A number we "
                   "can't place on one of those networks gets no price from this card.")
    no_prefix = live.filter(network__isnull=False).exclude(network__in=NetworkPrefix.objects.values("network")).count()
    if no_prefix:
        out.append(f"{no_prefix} network price{'s are' if no_prefix > 1 else ' is'} for networks with no number "
                   "prefixes on the shared list yet, so we can't tell which numbers are on them and the "
                   "whole-country price is used instead.")
    return out


def publish(card, effective_from, user=None, note=None):
    """Give the draft its version number and start date. Nothing else to do: from that date it's the
    version in use."""
    with transaction.atomic():
        refresh(card)
        last = (RateCard.objects.filter(account=card.account, side=card.side, channel=card.channel)
                .aggregate(v=Max("version"))["v"] or 0)
        card.version = last + 1
        card.effective_from = effective_from
        card.status = RateCard.PUBLISHED
        card.published_at = timezone.now()
        card.currency = card.currency or default_currency(card.account)
        if note is not None:
            card.note = note
        card.save()
    clear_cache()
    return card


def cancel(card):
    """Only a version that hasn't started yet can be cancelled; one in use is replaced by a new version."""
    if card.status != RateCard.PUBLISHED or card.effective_from <= timezone.now():
        return False
    card.status = RateCard.CANCELLED
    card.save(update_fields=["status"])
    clear_cache()
    return True


def add_full_stream(acc, country, rate, effective_from, user=None, network=None, channel=SMS):
    """Register a country the Supplier sends us in full, at the agreed price, as a new published version.
    An open draft gets the same line, so publishing it later doesn't undo this."""
    with transaction.atomic():
        draft = RateCard.objects.filter(account=acc, side=IN, channel=channel, status=RateCard.DRAFT).first()
        if draft:  # park it so the new version starts from the latest published one
            draft.status = "parked"
            draft.save(update_fields=["status"])
        card = draft_for(acc, IN, user, channel=channel)
        set_line(card, country, network, rate, full_stream=True)
        publish(card, effective_from, user, note=f"Full stream: {network or country}")
        if draft:
            draft.status = RateCard.DRAFT
            draft.save(update_fields=["status"])
            set_line(draft, country, network, rate, full_stream=True)
            refresh(draft)
    return card


# ---------- reading an uploaded rate card ----------

def _norm(s):
    return re.sub(r"[^a-z0-9]+", " ", str(s or "").lower()).strip()


COLUMNS = {  # names we recognise in the header row, best first
    "country": ("country", "country name", "destination", "destination name", "dest", "iso", "iso2",
                "iso code", "country iso"),
    "dial": ("country prefix", "country code", "dial code", "dialling code", "dialing code", "cc", "prefix",
             "country dial code"),
    "network": ("network", "network name", "operator", "operator name", "carrier", "mno", "brand"),
    "mccmnc": ("mccmnc", "mcc mnc", "hni", "plmn"),
    "mcc": ("mcc",),
    "mnc": ("mnc",),
    "rate": ("payout", "new rate", "new price", "rate", "price", "sms rate", "price per sms", "rate per sms",
             "rate per minute", "price per minute", "per minute", "rate min", "rate per min",
             "cost", "sell rate", "buy rate", "amount", "tariff"),
    "currency": ("currency", "ccy", "curr", "currency code"),
}
NOT_RATE = ("old", "previous", "prev", "current", "last")


def find_columns(headers):
    """{field: column index} from a header row."""
    names = [_norm(h) for h in headers]
    found = {}
    for field, wanted in COLUMNS.items():
        for w in wanted:
            hits = [i for i, n in enumerate(names)
                    if n == w or (field == "rate" and (n.startswith(w + " ") or n.endswith(" " + w)))]
            if field == "rate":
                hits = [i for i in hits if not set(names[i].split()) & set(NOT_RATE)]
            hits = [i for i in hits if i not in found.values()]
            if hits:
                found[field] = hits[0]
                break
    return found


MAX_RATE = Decimal("100000")


def parse_rate(text):
    t = str(text or "").strip().replace(" ", "")
    if not t:
        return None
    t = re.sub(r"^[^\d\-.,]+|[^\d.,]+$", "", t)  # currency signs or codes around the number
    if t.count(",") == 1 and "." not in t:
        t = t.replace(",", ".")  # 0,0125
    t = t.replace(",", "")
    try:
        v = Decimal(t)
    except InvalidOperation:
        raise ValueError(f"price “{text}” isn't a number")
    if not v.is_finite():
        raise ValueError(f"price “{text}” isn't a number")
    if v < 0:
        raise ValueError("price is below zero")
    if v >= MAX_RATE:  # prices are stored with 5 digits before the point (#381)
        raise ValueError(f"price “{text}” is too big")
    q = v.quantize(Decimal("0.00001"))
    if v and not q:  # would be stored as 0, a free route nobody asked for (#388)
        raise ValueError(f"price “{text}” is smaller than 0.00001, the smallest price we store")
    return q


def find_country(text, dial=""):
    s = str(text or "").strip()
    if s:
        c = (Country.objects.filter(name__iexact=s).first() or Country.objects.filter(iso2__iexact=s).first()
             or Country.objects.filter(dial_code=s.lstrip("+").lstrip("0")).first())
        if c:
            return c
        qs = Country.objects.filter(name__istartswith=s)
        if dial:
            qs = qs.filter(dial_code=dial) or qs
        if qs.count() == 1:
            return qs.first()
        return None
    d = re.sub(r"\D", "", str(dial or ""))
    found = list(Country.objects.filter(dial_code=d)[:2]) if d else []
    return found[0] if len(found) == 1 else None


def _network(row, cols, country):
    """The network a row names, or None for the whole country. A bare MCC (3 digits, e.g. 602) means the
    whole country, which is how many cards write it."""
    mcc = mnc = ""
    if "mccmnc" in cols:
        raw = re.sub(r"\D", "", row[cols["mccmnc"]])
        mcc, mnc = raw[:3], raw[3:]
    if "mcc" in cols and "mnc" in cols:
        mcc = mcc or re.sub(r"\D", "", row[cols["mcc"]])
        mnc = mnc or re.sub(r"\D", "", row[cols["mnc"]])
    if mcc and mnc:
        net = Network.objects.filter(mcc=mcc, mnc__in={mnc, mnc.zfill(2), mnc.zfill(3)}).select_related("country").first()
        if not net:
            raise ValueError(f"network {mcc}-{mnc} isn't on the shared network list")
        return net
    name = row[cols["network"]].strip() if "network" in cols else ""
    if name and _norm(name) not in ("all", "all networks", "any", "default", "other", "others", "rest", "all operators"):
        qs = Network.objects.filter(name__iexact=name)
        if country:
            qs = qs.filter(country=country)
        net = qs.first()
        if not net:
            raise ValueError(f"network “{name}” isn't on the shared network list. Add an MCCMNC column, "
                             "or leave the network blank for the whole country")
        return net
    return None


def _mcc_country(row, cols):
    raw = re.sub(r"\D", "", row[cols["mccmnc"]]) if "mccmnc" in cols else ""
    raw = raw or (re.sub(r"\D", "", row[cols["mcc"]]) if "mcc" in cols else "")
    if len(raw) >= 3:
        ids = set(Network.objects.filter(mcc=raw[:3]).values_list("country_id", flat=True))
        if len(ids) == 1:
            return Country.objects.get(pk=ids.pop())
    return None


def read_rows(sheets, currency=None, owner=""):
    """[(row number, country, network, rate)] and a list of problems, from imports.reader sheets.

    currency: the card's currency. When the file has a Currency column and any row names another
    currency, nothing is read: amounts are never converted, and a EUR price must not be billed as GBP.
    Rows with no currency, or the card's own, read as normal."""
    out, problems = [], []
    if currency:
        other = {}
        for sheet in sheets:
            cols = find_columns(sheet["headers"])
            if "currency" not in cols or "rate" not in cols:
                continue
            for row in sheet["rows"]:
                code = str(row[cols["currency"]] or "").strip().upper() if cols["currency"] < len(row) else ""
                if code and code != currency.upper():
                    other[code] = other.get(code, 0) + 1
        if other:
            whose = f"{owner}'s rate card" if owner else "this rate card"
            found = ", ".join(f"{n} row{'s' if n != 1 else ''} in {c}" for c, n in sorted(other.items()))
            return [], [f"Nothing was read: the file has {found}, but {whose} is in {currency.upper()}. "
                        f"Prices are never converted. Upload a {currency.upper()} card, or change the "
                        "card's currency first."]
    for sheet in sheets:
        cols = find_columns(sheet["headers"])
        if "rate" not in cols or not ({"country", "dial", "mccmnc", "mcc"} & set(cols)):
            continue
        numbers = sheet.get("row_numbers") or range(2, len(sheet["rows"]) + 2)
        for n, row in zip(numbers, sheet["rows"]):
            if not any(row):
                continue
            try:
                name = row[cols["country"]] if "country" in cols else ""
                dial = row[cols["dial"]] if "dial" in cols else ""
                country = find_country(name, dial) or (None if name.strip() else _mcc_country(row, cols))
                if name.strip() and not country:
                    raise ValueError(f"country “{name.strip()}” isn't one we know")
                net = _network(row, cols, country)
                country = country or (net.country if net else None)
                if not country:
                    raise ValueError("no country")
                if net and net.country_id != country.pk:
                    raise ValueError(f"network {net} is in {net.country}, not {country}")
                rate = parse_rate(row[cols["rate"]])
                if rate is None:
                    raise ValueError("no price")
                out.append((n, country, net, rate))
            except ValueError as e:
                problems.append(f"Row {n}: {e}.")
    if not out and not problems:
        problems.append("We couldn't find the columns. The file needs a Country column (or MCCMNC) and a "
                        "Payout, Rate or Price column.")
    return out, problems


@transaction.atomic
def merge(card, rows, whole_card=False):
    """Put uploaded prices on a draft. whole_card: a price not in the file is removed."""
    base = _baseline(card.account, card.side, card.channel)
    existing = {(l.country_id, l.network_id): l for l in card.lines.all()}
    seen = set()
    for _, country, net, rate in rows:
        key = (country.pk, net.pk if net else None)
        seen.add(key)
        line = existing.get(key) or RateCardLine(card=card, country=country, network=net)
        line.rate = rate
        classify(line, base)
        line.save()
        existing[key] = line
    removed = 0
    if whole_card:
        for key, line in existing.items():
            if key not in seen and line.rate is not None:
                line.rate = None
                classify(line, base)
                if line.previous_rate is None:
                    line.delete()
                else:
                    line.save()
                    removed += 1
    return len(seen), removed


def _kind(card):
    return "Voice" if card.channel == VOICE else "SMS"


# ---------- export, in the layout of a normal carrier rate card ----------

HEADERS = ["Country", "Country Prefix", "MCCMNC", "Currency", "Payout", "Effective date", "Change"]


def export_rows(card):
    lines = list(card.lines.select_related("country", "network").order_by("country__name", "network__name"))
    mccs = {}
    for cid, mcc in (Network.objects.filter(country_id__in={l.country_id for l in lines})
                     .values_list("country_id", "mcc").distinct()):
        mccs.setdefault(cid, set()).add(mcc)
    rows = []
    for l in lines:
        if l.network:
            mccmnc = f"{l.network.mcc}{l.network.mnc}"
        else:
            mccmnc = "/".join(sorted(mccs.get(l.country_id, ())))
        rows.append({
            "country": l.country.name + (f" - {l.network.name}" if l.network else ""),
            "dial": l.country.dial_code, "mccmnc": mccmnc, "currency": card.currency,
            "rate": l.rate, "previous": l.previous_rate, "change": l.get_change_display(), "change_key": l.change,
            "full_stream": l.full_stream,
            "effective": timezone.localtime(card.effective_from).date() if card.effective_from else None,
        })
    return rows


def _num(v):
    """Digits as a number (like a hand-made card), anything else as text."""
    return int(v) if isinstance(v, str) and v.isdigit() and not v.startswith("0") else v


def to_xlsx(card, blank=False):
    """Same layout as a carrier's card: one sheet, header row on a blue-grey band, Aptos Narrow 9 with
    medium borders, then one row per price. blank=True: just the header row, to fill in."""
    import io

    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.styles.colors import Color

    wb = Workbook()
    ws = wb.active
    ws.title = "Rate card"
    edge = Side(style="medium")
    box = Border(left=edge, right=edge, top=edge, bottom=edge)
    head_fill = PatternFill("solid", fgColor=Color(theme=3, tint=0.499984740745262))
    ws.append(HEADERS)
    for i, cell in enumerate(ws[1]):
        cell.font = Font(name="Aptos Narrow", size=9, bold=True, color="FFFFFFFF")
        cell.fill = head_fill
        cell.border = box
        cell.alignment = Alignment(horizontal="center" if i in (0, 4) else "left")
    if not blank:
        for r in export_rows(card):
            ws.append([r["country"], _num(r["dial"]), _num(r["mccmnc"]), r["currency"],
                       float(r["rate"]) if r["rate"] is not None else "Removed", r["effective"], r["change"]])
        for row in ws.iter_rows(min_row=2):
            for i, cell in enumerate(row):
                cell.font = Font(name="Aptos Narrow", size=9)
                cell.border = box
                cell.alignment = Alignment(horizontal="center" if i == 4 else "left")
                if i == 4 and isinstance(cell.value, float):
                    cell.number_format = "0.00000##"
                if i == 5:
                    cell.number_format = "dd/mm/yyyy"
    for col, width in zip("ABCDEFG", (26, 14, 12, 10, 10, 14, 11)):
        ws.column_dimensions[col].width = width
    ws.freeze_panes = "A2"
    buf = io.BytesIO()
    safe_xlsx(wb).save(buf)
    return buf.getvalue()


def to_csv(card):
    import csv
    import io
    buf = io.StringIO()
    w = csv_writer(buf)
    w.writerow(HEADERS)
    for r in export_rows(card):
        w.writerow([r["country"], r["dial"], r["mccmnc"], r["currency"],
                    r["rate"] if r["rate"] is not None else "Removed",
                    r["effective"].strftime("%d/%m/%Y") if r["effective"] else "", r["change"]])
    return buf.getvalue()


def to_pdf(card, company=""):
    import io
    from xml.sax.saxutils import escape

    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=15 * mm, rightMargin=15 * mm, topMargin=15 * mm,
                            bottomMargin=15 * mm, title=f"{card.account} {_kind(card)} rate card")
    st = getSampleStyleSheet()
    when = timezone.localtime(card.effective_from).strftime("%d %b %Y") if card.effective_from else "not set"
    story = [Paragraph(escape(f"{card.account} {_kind(card)} rate card"), st["Title"]),
             Paragraph(escape(f"{company + ' · ' if company else ''}Version {card.version or 'draft'} · effective {when}"
                              f" · prices per {'minute' if card.channel == VOICE else 'SMS'} in {card.currency}"), st["Normal"])]
    if card.note:
        story.append(Paragraph(escape(card.note), st["Normal"]))
    story.append(Spacer(1, 6 * mm))
    data = [HEADERS]
    for r in export_rows(card):
        data.append([r["country"], r["dial"], r["mccmnc"], r["currency"],
                     f"{r['rate']:f}".rstrip("0").rstrip(".") if r["rate"] is not None else "Removed",
                     r["effective"].strftime("%d/%m/%Y") if r["effective"] else "", r["change"]])
    t = Table(data, repeatRows=1, colWidths=[52 * mm, 22 * mm, 22 * mm, 17 * mm, 18 * mm, 24 * mm, 20 * mm])
    t.setStyle(TableStyle([
        ("FONT", (0, 0), (-1, -1), "Helvetica", 8.5), ("FONT", (0, 0), (-1, 0), "Helvetica-Bold", 8.5),
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#8497B0")), ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("GRID", (0, 0), (-1, -1), 0.75, colors.black), ("ALIGN", (4, 0), (4, -1), "CENTER"),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE")]))
    story.append(t)
    doc.build(story)
    return buf.getvalue()
