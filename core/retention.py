"""Clearing old SMS and call records.

Each portal chooses how long single records are kept (Portal settings, 12 months unless changed).
Once a day every month older than that is cleared, a whole month at a time, in the portal's own time
zone. Just before a month goes, its totals per account are written to crm.RecordTotal, and invoices and
statements already made keep their frozen totals, so the money history survives. Queued or in-flight
outbound messages are never touched.

    manage.py clear_old_records --dry-run     # say what would go, change nothing
"""
from core.csvsafe import csv_writer
import os
import logging
from datetime import date, datetime, time
from decimal import Decimal

from django.db import transaction
from django.db.models import Count, Q, Sum
from django.utils import timezone

from .tenancy import use_tenant
from .timezones import portal_time, zone_of

log = logging.getLogger("core.retention")
ZERO = Decimal(0)


def _months_back(d: date, n: int) -> date:
    y, m = divmod(d.year * 12 + d.month - 1 - n, 12)
    return date(y, m + 1, 1)


def _next_month(d: date) -> date:
    return _months_back(d, -1)


def cutoff(tenant, today: date | None = None):
    """First day (portal time) of the oldest month still kept, or None when the portal keeps everything.
    This month so far always counts as kept, plus the full months before it."""
    months = tenant.keep_records_months
    if not months:
        return None
    today = today or timezone.localdate(timezone=zone_of(tenant))
    return _months_back(today.replace(day=1), months)


def cleared(tenant, day: date) -> bool:
    """True when single records for `day` have already been cleared in this portal."""
    before = getattr(tenant, "records_cleared_before", None)
    return bool(before and day < before)


def _start(tenant, d: date):
    return timezone.make_aware(datetime.combine(d, time.min), zone_of(tenant))


def _sources():
    from sms.models import Message
    from voice.models import Call
    from wholesale.models import OutboundMessage as Out, Reply
    return [(Message, "received_at", Q()), (Call, "start_stamp", Q()),
            # Handset replies carry no charge, so they need no totals. They go before the messages they answer.
            (Reply, "received_at", ~Q(state__in=[Reply.PENDING, Reply.SENDING, Reply.FAILED])),
            # Something still queued or waiting for its receipt is live work, however old.
            (Out, "created_at", ~Q(status__in=[Out.QUEUED, Out.SUBMITTED]))]


def _month_totals(tenant, start, end):
    """[(traffic, role, account_id, currency, count, completed, seconds, amount)] for one month."""
    from crm.models import RecordTotal as T
    from sms.models import Message
    from voice.models import Call
    from wholesale.models import OutboundMessage as Out, wholesale_currency
    out = []
    sms = Message.objects.filter(tenant=tenant, received_at__gte=start, received_at__lt=end)
    done = Count("pk", filter=Q(status=Message.FORWARDED))
    for r in (sms.filter(supplier__isnull=False, number__isnull=False).values("supplier", "currency")
              .annotate(n=Count("pk"), c=done, a=Sum("rate_in"))):
        out.append((T.SMS_IN, "supplier", r["supplier"], r["currency"], r["n"], r["c"], 0, r["a"]))
    for r in (sms.filter(client__isnull=False).exclude(status__in=[Message.BLOCKED, Message.NO_ROUTE])
              .values("client", "currency").annotate(n=Count("pk"), c=done, a=Sum("rate_out"))):
        out.append((T.SMS_IN, "client", r["client"], r["currency"], r["n"], r["c"], 0, r["a"]))
    calls = Call.objects.filter(tenant=tenant, start_stamp__gte=start, start_stamp__lt=end)
    from crm.statements import SUPPLIER_CALLS  # same calls as the Supplier's invoice (#119)
    for role, field, amount, extra in (("supplier", "supplier", "due_in", SUPPLIER_CALLS),
                                       ("client", "client", "due_out", Q())):
        for r in (calls.filter(extra, **{f"{field}__isnull": False}).values(field, "currency")
                  .annotate(n=Count("pk"), c=Count("pk", filter=Q(billsec__gt=0)), s=Sum("billable_seconds"),
                            a=Sum(amount))):
            out.append((T.VOICE, role, r[field], r["currency"], r["n"], r["c"], r["s"] or 0, r["a"]))
    # Same rule as the clearing itself: in-flight messages stay, so they are counted when they go.
    sent = (Out.objects.filter(tenant=tenant, created_at__gte=start, created_at__lt=end, test=False)
            .exclude(status__in=[Out.QUEUED, Out.SUBMITTED]))
    cur = wholesale_currency(tenant)
    ok = Count("pk", filter=Q(status=Out.DELIVERED))
    for r in sent.values("customer").annotate(n=Count("pk"), c=ok, a=Sum("charged")):
        out.append((T.SMS_OUT, "customer", r["customer"], cur, r["n"], r["c"], 0, r["a"]))
    for r in sent.filter(vendor__isnull=False).values("vendor").annotate(n=Count("pk"), c=ok, a=Sum("buy_rate")):
        out.append((T.SMS_OUT, "vendor", r["vendor"], cur, r["n"], r["c"], 0, r["a"]))
    return out


DELETE_BATCH = int(os.environ.get("RETENTION_DELETE_BATCH", "5000"))


def clear_portal(tenant, dry_run=False, today: date | None = None):
    """Clear every month older than the portal keeps. Returns the number of records cleared
    (or that would be, on a dry run)."""
    from crm.models import Account, RecordTotal
    keep_from = cutoff(tenant, today)
    if keep_from is None:
        return 0
    total = 0
    with use_tenant(tenant), portal_time(tenant):
        limit = _start(tenant, keep_from)
        # tenant= is spelled out on purpose: a delete must never lean on the automatic portal filter alone.
        sources = [(model, field, model.objects.filter(extra, tenant=tenant, **{f"{field}__lt": limit}))
                   for model, field, extra in _sources()]
        oldest = [qs.order_by(field).values_list(field, flat=True).first() for _, field, qs in sources]
        oldest = [o for o in oldest if o]
        if oldest:
            month = timezone.localtime(min(oldest)).date().replace(day=1)
            names = dict(Account.objects.values_list("pk", "title"))
            while month < keep_from:
                start, end = _start(tenant, month), _start(tenant, _next_month(month))
                with transaction.atomic():
                    rows = [] if dry_run else _month_totals(tenant, start, end)
                    for traffic, role, account, currency, n, c, secs, amount in rows:
                        RecordTotal.objects.create(
                            tenant=tenant, month=month, traffic=traffic, role=role, account_id=account,
                            account_name=str(names.get(account, ""))[:120], currency=currency or "", count=n,
                            completed=c, minutes=(Decimal(secs) / 60).quantize(Decimal("0.01")),
                            amount=amount or ZERO)
                    for model, field, qs in sources:
                        part = qs.filter(**{f"{field}__gte": start, f"{field}__lt": end})
                        if dry_run:
                            total += part.count()
                            continue
                        # In batches: a busy month is millions of rows, and one delete() loads every row (and
                        # what points at it) into memory first, which would kill the service.
                        while True:
                            ids = list(part.values_list("pk", flat=True)[:DELETE_BATCH])
                            if not ids:
                                break
                            total += model.objects.filter(tenant=tenant, pk__in=ids).delete()[0]
                month = _next_month(month)
        if not dry_run and tenant.records_cleared_before != keep_from and (
                tenant.records_cleared_before is None or keep_from > tenant.records_cleared_before):
            type(tenant).objects.filter(pk=tenant.pk).update(records_cleared_before=keep_from)
            tenant.records_cleared_before = keep_from
    if total:
        log.info("%s: %s %s records older than %s", tenant, "would clear" if dry_run else "cleared", total, keep_from)
    return total


def clear_all(dry_run=False):
    from .models import Tenant
    done = {}
    for tenant in Tenant.objects.all():
        try:
            done[tenant.name] = clear_portal(tenant, dry_run)
        except Exception:  # noqa: BLE001  (one portal's trouble must not stop the others)
            log.exception("Clearing old records failed for %s", tenant)
    return done


def totals_csv(tenant):
    """Every cleared month's totals for a portal, as CSV text."""
    import csv
    import io
    from crm.models import RecordTotal
    buf = io.StringIO()
    w = csv_writer(buf)
    w.writerow(["Month", "Traffic", "Account type", "Account", "Currency", "Messages or calls",
                "Delivered or connected", "Billable minutes", "Amount"])
    with use_tenant(tenant):
        for r in RecordTotal.objects.filter(tenant=tenant):
            w.writerow([f"{r.month:%Y-%m}", r.get_traffic_display(), r.get_role_display(), r.account_name,
                        r.currency, r.count, r.completed, f"{r.minutes:.2f}", f"{r.amount:.5f}"])
    return buf.getvalue()
