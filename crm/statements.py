"""Volumes, statements and invoices per account.

Supplier side: traffic the supplier sent to our numbers. They pay us (Due In) -> Invoice.
Client side:   traffic we passed to the client. We pay them (Due Out) -> Statement.
Both cover SMS and voice. A wholesale (Outbound SMS) customer is also on the supplier side: they pay us
for the messages they sent through us, at the price held on each message (`charged`). Amounts come from the rates copied onto each SMS and call when it
arrived, so a document for a past month never changes when rates are edited later.
"""
from core.csvsafe import csv_writer
import calendar
import csv
import io
from datetime import date, datetime, time, timedelta
from decimal import Decimal


from django.conf import settings
from django.db import transaction
from django.db.models import Case, CharField, Count, F, Q, Sum, Value, When
from django.db.models.functions import Coalesce, TruncDate, TruncMonth
from django.template.loader import render_to_string
from django.utils import timezone

from core import retention
from core.timezones import billing_time, billing_zone, zone_label
from emails import sender
from emails.models import EmailLog
from sms.models import Message
from voice.models import Call
from .models import Document

SUPPLIER, CLIENT = "supplier", "client"
BREAKDOWNS = [("month", "Month"), ("day", "Day"), ("group", "Billing group"), ("country", "Country"),
              ("number", "Number")]
ZERO = Decimal(0)


def month_bounds(month: str | date | None = None):
    """'2026-10' -> (first day, last day) as dates. None = last full month."""
    if month is None:
        first_this = timezone.localdate().replace(day=1)
        d = (first_this - timedelta(days=1)).replace(day=1)
    elif isinstance(month, date):
        d = month.replace(day=1)
    else:
        d = datetime.strptime(month, "%Y-%m").date()
    return d, d.replace(day=calendar.monthrange(d.year, d.month)[1])


def week_bounds(day: date):
    """The Monday-to-Sunday week that holds `day`."""
    first = day - timedelta(days=day.weekday())
    return first, first + timedelta(days=6)


def is_weekly(account):
    t = account.payment_terms
    return bool(t and t.cycle == "weekly")


def period_bounds(key: str):
    """A period in a link: '2026-10' is that month, '2026-11-30' the week starting that Monday."""
    if len(key) == 7:
        return month_bounds(key)
    return week_bounds(date.fromisoformat(key))


def period_key(first: date, last: date):
    return f"{first:%Y-%m}" if is_month(first, last) else f"{first:%Y-%m-%d}"


def is_month(first: date, last: date):
    return first.day == 1 and last == month_bounds(first)[1]


def last_period(account, today: date | None = None):
    """The last full period the account is invoiced for: last week (weekly terms) or last month,
    counted in the account's billing time zone."""
    today = today or timezone.localdate(timezone=billing_zone(account))
    if is_weekly(account):
        return week_bounds(today - timedelta(days=7))
    return month_bounds(today.replace(day=1) - timedelta(days=1))


def recent_periods(account, n=6, today: date | None = None):
    """[(first, last)] of the last n full periods, newest first."""
    first, last = last_period(account, today)
    out = []
    for _ in range(n):
        out.append((first, last))
        first, last = (week_bounds(first - timedelta(days=7)) if is_weekly(account)
                       else month_bounds(first - timedelta(days=1)))
    return out


def vat_rate(account, kind):
    """VAT % on this document: invoices only (statements are what we owe clients; their VAT is on their
    own invoice to us). The account's own rate if set, else the portal's."""
    if kind != Document.INVOICE:
        return ZERO
    rate = account.vat_rate if account.vat_rate is not None else account.tenant.vat_rate
    return Decimal(rate or 0)


def due_date(account, kind, last: date):
    t = account.payment_terms
    return last + timedelta(days=t.interval_2) if kind == Document.INVOICE and t else None


def aware_range(first: date, last: date):
    tz = timezone.get_current_timezone()
    return (timezone.make_aware(datetime.combine(first, time.min), tz),
            timezone.make_aware(datetime.combine(last, time.max), tz))


def _sms(account, side, start, end):
    qs = Message.objects.filter(received_at__range=(start, end))
    if side == SUPPLIER:
        return qs.filter(supplier=account, number__isnull=False), "rate_in"
    return qs.filter(client=account).exclude(status__in=[Message.BLOCKED, Message.NO_ROUTE]), "rate_out"


# Calls the Supplier pays us for (#119, Jaden 18 Dec 2026): calls to our numbers, and calls to numbers that
# aren't ours that we carried on to a Client (wholesale). Calls we sent back carry no money and stay off.
CARRIED_ON = "Carried on"  # voice.Call.service for a call we carried on (voice/billing.py)
CARRIED_ON_CALLS = "Carried-on calls"  # their own line on statements and invoices
SUPPLIER_CALLS = Q(number__isnull=False) | Q(service=CARRIED_ON)


def _calls(account, side, start, end):
    qs = Call.objects.filter(start_stamp__range=(start, end))
    if side == SUPPLIER:
        return qs.filter(SUPPLIER_CALLS, supplier=account), "due_in"
    return qs.filter(client=account), "due_out"


SMS_KEYS = {"month": TruncMonth("received_at"), "day": TruncDate("received_at"), "group": F("billing_group__title"),
            "country": F("billing_group__country__name"), "number": F("destination")}
OUT_KEYS = {"month": TruncMonth("created_at"), "day": TruncDate("created_at"),
            "group": Value("Outbound SMS", output_field=CharField()),
            "country": F("country__name"), "number": F("destination")}
CALL_KEYS = {"month": TruncMonth("start_stamp"), "day": TruncDate("start_stamp"),
             "group": Case(When(service=CARRIED_ON, then=Value(CARRIED_ON_CALLS)), default=F("billing_group__title"),
                           output_field=CharField()),
             "country": Coalesce(F("billing_group__country__name"), F("country__name")),
             "number": F("number_called")}


def _outbound(account, side, start, end):
    """Wholesale messages the customer is billed for: live traffic with a charge on it. Refused,
    refunded (e.g. undelivered on "only when delivered" terms) and test-bind messages carry no charge."""
    if side != SUPPLIER:
        return None
    from wholesale.models import OutboundMessage
    return OutboundMessage.objects.filter(customer=account, created_at__range=(start, end), test=False,
                                          charged__gt=0)


def volumes(account, side, start, end, channel="all", by="month"):
    """Rows of {key, sms, sms_amount, out_sms, out_amount, calls, connected, minutes, voice_amount, total,
    currency}. out_* is wholesale Outbound SMS the account sent through us (supplier side only)."""
    rows = {}

    def row(key, cur):
        return rows.setdefault((key, cur), {"key": key, "currency": cur, "sms": 0, "sms_amount": ZERO, "out_sms": 0,
                                            "out_amount": ZERO, "calls": 0, "connected": 0, "secs": 0,
                                            "voice_amount": ZERO})

    if channel in ("all", "sms"):
        qs, amount = _sms(account, side, start, end)
        for r in qs.annotate(k=SMS_KEYS[by]).values("k", "currency").annotate(n=Count("pk"), amt=Sum(amount)):
            x = row(r["k"], r["currency"])
            x["sms"] += r["n"]
            x["sms_amount"] += r["amt"] or ZERO
        out = _outbound(account, side, start, end)
        if out is not None:
            from wholesale.models import wholesale_currency
            cur = wholesale_currency(account.tenant_id)
            for r in out.order_by().annotate(k=OUT_KEYS[by]).values("k").annotate(n=Count("pk"), amt=Sum("charged")):
                x = row(r["k"], cur)
                x["out_sms"] += r["n"]
                x["out_amount"] += r["amt"] or ZERO
    if channel in ("all", "voice"):
        qs, amount = _calls(account, side, start, end)
        for r in qs.annotate(k=CALL_KEYS[by]).values("k", "currency").annotate(
                n=Count("pk"), c=Count("pk", filter=Q(billsec__gt=0)), s=Sum("billable_seconds"), amt=Sum(amount)):
            x = row(r["k"], r["currency"])
            x["calls"] += r["n"]
            x["connected"] += r["c"]
            x["secs"] += r["s"] or 0
            x["voice_amount"] += r["amt"] or ZERO
    out = []
    for x in rows.values():
        if isinstance(x["key"], datetime):
            x["key"] = timezone.localtime(x["key"]).date() if timezone.is_aware(x["key"]) else x["key"].date()
        x["minutes"] = Decimal(x["secs"]) / 60
        x["total"] = x["sms_amount"] + x["out_amount"] + x["voice_amount"]
        out.append(x)
    out.sort(key=lambda x: (str(x["key"] or ""), x["currency"]))
    return out


def totals(rows):
    t = {"sms": 0, "sms_amount": ZERO, "out_sms": 0, "out_amount": ZERO, "calls": 0, "connected": 0, "minutes": ZERO, "voice_amount": ZERO,
         "total": ZERO}
    for r in rows:
        for k in t:
            t[k] += r[k]
    t["currencies"] = sorted({r["currency"] for r in rows if r["currency"]})
    # Money in different currencies is never added together (#118). With more than one currency, show
    # by_currency, not the overall money figures above.
    t["by_currency"] = []
    for code in t["currencies"]:
        mine = [r for r in rows if r["currency"] == code]
        t["by_currency"].append({"code": code, **{k: sum((r[k] for r in mine), ZERO)
                                                  for k in ("sms_amount", "out_amount", "voice_amount", "total")}})
    t["mixed"] = len(t["currencies"]) > 1
    return t


def default_currency(account):
    return account.currency.code if account.currency else ""


def _effective(rows, own):
    """Rows with no currency recorded are charged in the account's own currency. Used everywhere a document
    picks, filters or lists currencies, so each charge lands on exactly one document."""
    for r in rows:
        r["currency"] = r["currency"] or own
    return rows


def currencies_in(account, kind, first, last):
    """The currencies an account has charges in for one period, its own currency first. "" only when a charge
    has no currency and the account has none set either."""
    own = default_currency(account)
    with billing_time(account):
        start, end = aware_range(first, last)
        found = {r["currency"] for r in _effective(volumes(account, side_for(kind), start, end), own)}
    return sorted(found, key=lambda c: (c != own, c))


def period_currencies(account, kind, first, last):
    """Every currency a document for this period can be in: those with charges, plus any already made."""
    made = Document.objects.filter(account=account, kind=kind, period_start=first).values_list("currency", flat=True)
    return set(currencies_in(account, kind, first, last)) | set(made)


def pick_currency(account, kind, first, last, currency=None):
    """The currency one document is for: the one asked for, else the account's own, else the first used."""
    if currency:
        return currency
    found = currencies_in(account, kind, first, last)
    if found:
        return found[0]
    # No records (none yet, or cleared by core.retention): the period's first document, else the account's own.
    made = Document.objects.filter(account=account, kind=kind, period_start=first).order_by("pk").first()
    return made.currency if made else default_currency(account)


def _in_currency(rows, code, own):
    return [r for r in _effective(rows, own) if r["currency"] == code]


def rows_csv(rows, by_label):
    buf = io.StringIO()
    w = csv_writer(buf)
    out = any(r["out_sms"] for r in rows)
    w.writerow([by_label, "Currency", "SMS", "SMS amount"] + (["Outbound SMS", "Outbound SMS amount"] if out else [])
               + ["Calls", "Connected", "Billable minutes", "Voice amount", "Total"])
    for r in rows:
        w.writerow([r["key"] if r["key"] is not None else "(none)", r["currency"], r["sms"], f'{r["sms_amount"]:.5f}']
                   + ([r["out_sms"], f'{r["out_amount"]:.5f}'] if out else []) + [
                    r["calls"], r["connected"], f'{r["minutes"]:.2f}', f'{r["voice_amount"]:.5f}',
                    f'{r["total"]:.5f}'])
    return buf.getvalue()


def is_wholesale_customer(account):
    from wholesale.models import Customer
    return Customer.objects.filter(account=account).exists()


def sides(account):
    supplier = account.is_supplier or is_wholesale_customer(account)
    return [s for s, ok in ((SUPPLIER, supplier), (CLIENT, account.is_client)) if ok]


def kind_for(side):
    return Document.INVOICE if side == SUPPLIER else Document.STATEMENT


def side_for(kind):
    return SUPPLIER if kind == Document.INVOICE else CLIENT


def document_context(account, kind, first, last, doc=None, currency=None):
    """One document is always in one currency (#118): the document's own, the one asked for, or the
    account's own. Charges in other currencies are on their own documents for the same period."""
    code = doc.currency if doc else pick_currency(account, kind, first, last, currency)
    own = default_currency(account)
    # The period is cut on the account's billing time zone, not the zone the portal's screens use.
    with billing_time(account):
        start, end = aware_range(first, last)
        side = side_for(kind)
        all_daily = volumes(account, side, start, end, by="day")
        daily = _in_currency(all_daily, code, own)
        all_by_group = volumes(account, side, start, end, by="group")
        by_group = _in_currency(all_by_group, code, own)
        today = timezone.localdate()
    others = sorted({r["currency"] for r in _effective(all_daily, own) if r["currency"] and r["currency"] != code})
    t = totals(daily)
    # The single records behind an old period may have been cleared (core.retention). The document's
    # own frozen totals are then the record, so show those instead of an empty month.
    was_cleared = retention.cleared(account.tenant, first)
    # A sent document never changes (#118 review): if the records now add up differently (an invoice made
    # before documents were split per currency, or records that arrived late), show what was sent.
    legacy = bool(doc and doc.sent_at and is_legacy_mixed(doc, all_daily))
    frozen = bool(doc and doc.sent_at and not was_cleared and t["total"].quantize(Decimal("0.01")) != doc.total)
    if legacy:  # the records it was made from, in every currency they were in
        daily, by_group = all_daily, all_by_group
    if was_cleared:
        daily, by_group = [], []
    if was_cleared or frozen:
        if doc:
            t = {"sms": doc.sms_count, "sms_amount": doc.sms_amount, "out_sms": doc.out_sms_count,
                 "out_amount": doc.out_sms_amount, "calls": doc.calls, "connected": doc.calls,
                 "minutes": doc.minutes, "voice_amount": doc.voice_amount, "total": doc.total,
                 "currencies": [doc.currency] if doc.currency else [], "by_currency": [], "mixed": False}
    if legacy:
        others = []  # this period has no separate per-currency documents
    number = doc.number if doc else doc_number(account, kind, first, last, code)
    rate = doc.vat_rate if doc else vat_rate(account, kind)
    vat = doc.vat_amount if doc else (t["total"] * rate / 100).quantize(Decimal("0.01"))
    return {"vat_rate": rate, "vat_amount": vat, "total_due": t["total"].quantize(Decimal("0.01")) + vat,
            "due_date": doc.due_date if doc else due_date(account, kind, last),
            "period_label": _label(first, last),
            "acc": account, "kind": kind, "kind_label": dict(Document.KINDS)[kind], "number": number,
            "cleared": was_cleared, "frozen": frozen, "legacy_mixed": legacy,
            "first": first, "last": last, "daily": daily, "by_group": by_group, "t": t, "doc": doc,
            "currency": code, "other_currencies": others,
            # Each portal's own company and bank details, never another portal's.
            "company_name": account.tenant.legal_name, "company_details": account.tenant.company_details,
            "address": account.addresses.first(), "issued": timezone.localtime(doc.created_at, billing_zone(account)).date() if doc else today,
            "billing_zone": zone_label(billing_zone(account))}


def _label(first, last):
    if is_month(first, last):
        return f"{first:%B %Y}"
    return f"{first.day} {first:%b} to {last.day} {last:%b %Y}"


def doc_number(account, kind, first, last=None, currency=""):
    """INV-202612-0007 for a month, INV-20261130-0007 for the week starting 30 Nov. With charges in more than
    one currency (#118), the account's own currency keeps the plain number and each other currency gets its
    code on the end (INV-202612-0007-USD). With no currency set on the account, the period's first document
    keeps the plain number. A number already given out never changes."""
    stamp = f"{first:%Y%m}" if last is None or is_month(first, last) else f"{first:%Y%m%d}"
    base = f'{"INV" if kind == Document.INVOICE else "ST"}-{stamp}-{account.pk:04d}'
    if not currency:
        return base
    if Document.objects.filter(number=base).exclude(currency=currency).exists():
        return f"{base}-{currency}"  # e.g. an old document made before #118 already holds the plain number
    own = default_currency(account)
    return base if currency == own or not own else f"{base}-{currency}"


def is_legacy_mixed(doc, rows):
    """A document sent before #118 that added several currencies into one total."""
    codes = {r["currency"] for r in rows}
    return len(codes) > 1 and sum((r["total"] for r in rows), ZERO).quantize(Decimal("0.01")) == doc.total


def create_documents(account, kind, first, last=None):
    """One document per currency the account has charges in for the period (#118), its own currency first.
    Without `last`, the month. A period already billed on one mixed document before #118 isn't billed
    again: its sent document stands as it is."""
    if last is None:
        first, last = month_bounds(first)
    made = list(Document.objects.filter(account=account, kind=kind, period_start=first))
    if any(d.sent_at for d in made):
        with billing_time(account):
            start, end = aware_range(first, last)
            rows = _effective(volumes(account, side_for(kind), start, end), default_currency(account))
        if any(d.sent_at and is_legacy_mixed(d, rows) for d in made):
            return made
    codes = currencies_in(account, kind, first, last)
    if not codes:  # no charges (or records cleared): the documents already made, else one in its own currency
        made = list(Document.objects.filter(account=account, kind=kind, period_start=first))
        return made or [create_document(account, kind, first, last)]
    return [create_document(account, kind, first, last, code) for code in codes]


@transaction.atomic
def create_document(account, kind, first, last=None, currency=None):
    """Create (or refresh, while unsent) the document for one period in one currency. Without `last`, the
    month. Without `currency`, the account's own (or the first it has charges in)."""
    if last is None:
        first, last = month_bounds(first)
    code = pick_currency(account, kind, first, last, currency)
    doc = Document.objects.filter(account=account, kind=kind, period_start=first, currency=code).first()
    if doc and retention.cleared(account.tenant, first):
        return doc  # its records are gone: recounting would wipe the totals it holds
    ctx = document_context(account, kind, first, last, None, code)
    t = ctx["t"]
    values = dict(period_end=last, currency=code, sms_count=t["sms"], sms_amount=t["sms_amount"],
                  out_sms_count=t["out_sms"], out_sms_amount=t["out_amount"],
                  calls=t["calls"], minutes=t["minutes"].quantize(Decimal("0.01")),
                  voice_amount=t["voice_amount"], total=t["total"].quantize(Decimal("0.01")),
                  vat_rate=ctx["vat_rate"], vat_amount=ctx["vat_amount"], due_date=ctx["due_date"])
    if doc:
        if not doc.sent_at:  # an unsent draft is refreshed; a sent one is never changed
            Document.objects.filter(pk=doc.pk).update(**values)
            doc.refresh_from_db()
    else:
        from django.db import IntegrityError, transaction
        try:
            with transaction.atomic():
                doc = Document.objects.create(account=account, kind=kind, period_start=first,
                                              number=doc_number(account, kind, first, last, code), **values)
        except IntegrityError:
            # Someone else (the hourly run, another tab) made it a moment ago (#348): use theirs.
            doc = Document.objects.filter(account=account, kind=kind, period_start=first, currency=code).first()
            if doc is None:
                raise
            if not doc.sent_at:
                Document.objects.filter(pk=doc.pk).update(**values)
                doc.refresh_from_db()
    return doc


def recipients(account):
    return [e.strip() for e in account.billing_email.replace(";", ",").split(",") if e.strip()]


def send_document(doc, to=None):
    """Email the document (HTML body + CSV of daily volumes). Returns True when sent."""
    to = to or recipients(doc.account)
    if not to:
        doc.last_error = "No billing email on the account"
        doc.save(update_fields=["last_error"])
        return False
    ctx = document_context(doc.account, doc.kind, doc.period_start, doc.period_end, doc)
    html = render_to_string("crm/document.html", {**ctx, "email": True})
    text = render_to_string("crm/document_email.txt", ctx)
    tenant = doc.account.tenant
    if not sender.configured():  # don't mark it sent; the next hourly run sends it once email is on
        doc.last_error = sender.OFF_ERROR
        doc.save(update_fields=["last_error"])
        return False
    subject = f'{ctx["kind_label"]} {doc.number} from {tenant.legal_name} ({doc.period_label})'
    # Sent from the platform's address (so SPF/DKIM pass) under the portal's name; replies go to the portal.
    result = sender.send(EmailLog.INVOICE, subject, to, text, html=html,
                         attachments=[(f"{doc.number}-daily.csv", rows_csv(ctx["daily"], "Day"), "text/csv")],
                         reply_to=[tenant.billing_email] if tenant.billing_email else None,
                         from_name=tenant.legal_name, tenant=tenant)
    if not result.ok:  # recorded; the next run retries
        doc.last_error = result.error
        doc.save(update_fields=["last_error"])
        return False
    doc.sent_at, doc.sent_to, doc.last_error = timezone.now(), ", ".join(to)[:300], ""
    doc.save(update_fields=["sent_at", "sent_to", "last_error"])
    return True
