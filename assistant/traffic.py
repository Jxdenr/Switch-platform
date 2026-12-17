"""Which routes dropped (or grew) today: the AI's look-up for "which route dropped the most today?".

Each route's traffic in a period is compared with the same span the day before and the same span a week
earlier, so "today" at 10 AM is compared with yesterday midnight to 10 AM, not with all of yesterday.

Routes:
  outbound SMS  Supplier > country > Client (no Client = refused or sent back, still the Supplier's traffic)
  inbound SMS   Supplier > Client, SMS to our numbers
  calls         Supplier > country > Client, in billed minutes

Read-only. Counts only: no money, so it needs no Money section.
"""
from datetime import timedelta

from django.db.models import Count, Sum
from django.utils import timezone

MAX_HOURS = 24 * 7
TOP = 10


def _window(ctx, period, hours):
    now = ctx.now or timezone.now()
    if period == "today":
        start = timezone.localtime(now).replace(hour=0, minute=0, second=0, microsecond=0)
        if now - start < timedelta(minutes=30):  # just after midnight: "today" means the last day
            start, label = now - timedelta(hours=24), "the last 24 hours"
        else:
            label = f"today so far (midnight to {timezone.localtime(now):%H:%M})"
    else:
        try:
            h = max(1, min(int(hours or 24), MAX_HOURS))
        except (TypeError, ValueError):
            h = 24
        start, label = now - timedelta(hours=h), f"the last {h} hours"
    return start, now, label


def _counts(kind, start, end):
    """{(supplier_id, country_id, client_id): volume} for one span."""
    if kind == "outbound_sms":
        from wholesale.models import OutboundMessage as OM
        qs = (OM.objects.filter(created_at__gte=start, created_at__lt=end, test=False)
              .values("customer_id", "country_id", "vendor_id").annotate(v=Count("pk")))
        return {(r["customer_id"], r["country_id"], r["vendor_id"]): r["v"] for r in qs}
    if kind == "inbound_sms":
        from sms.models import Message
        qs = (Message.objects.filter(received_at__gte=start, received_at__lt=end)
              .values("supplier_id", "client_id").annotate(v=Count("pk")))
        return {(r["supplier_id"], None, r["client_id"]): r["v"] for r in qs}
    from voice.models import Call
    qs = (Call.objects.filter(start_stamp__gte=start, start_stamp__lt=end)
          .values("supplier_id", "country_id", "client_id").annotate(v=Sum("billable_seconds")))
    return {(r["supplier_id"], r["country_id"], r["client_id"]): round((r["v"] or 0) / 60, 1) for r in qs}


def _pct(now, before):
    if not before:
        return None
    return round((now - before) / before * 100, 1)


def _names(keys):
    from core.models import Country
    from crm.models import Account
    acc = {a.pk: a.title for a in Account.objects.filter(pk__in={k for s, _, c in keys for k in (s, c) if k})}
    cty = {c.pk: c.name for c in Country.objects.filter(pk__in={k[1] for k in keys if k[1]})}
    return acc, cty


def _section(kind, start, end):
    span = end - start
    now = _counts(kind, start, end)
    day = _counts(kind, start - timedelta(days=1), end - timedelta(days=1))
    week = _counts(kind, start - timedelta(days=7), end - timedelta(days=7))
    keys = set(now) | set(day) | set(week)
    acc, cty = _names(keys)
    unit = "minutes" if kind == "calls" else "SMS"
    rows = []
    for k in keys:
        s, c, cl = k
        n, d, w = now.get(k, 0), day.get(k, 0), week.get(k, 0)
        rows.append({"supplier": acc.get(s, "unknown"), "supplier_id": s,
                     "country": cty.get(c) if c else None,
                     "client": acc.get(cl) if cl else ("no Client (refused or sent back)" if kind == "outbound_sms"
                                                       else "no Client"),
                     "client_id": cl, "now": n, "day_before": d, "week_ago": w,
                     "change_vs_day_before": n - d, "pct_vs_day_before": _pct(n, d),
                     "pct_vs_week_ago": _pct(n, w), "stopped": n == 0 and d > 0})
    drops = sorted((r for r in rows if r["change_vs_day_before"] < 0), key=lambda r: r["change_vs_day_before"])
    rises = sorted((r for r in rows if r["change_vs_day_before"] > 0), key=lambda r: -r["change_vs_day_before"])
    tot = lambda m: round(sum(m.values()), 1)  # noqa: E731
    return {"unit": unit, "total_now": tot(now), "total_day_before": tot(day), "total_week_ago": tot(week),
            "pct_vs_day_before": _pct(tot(now), tot(day)), "routes_compared": len(rows),
            "biggest_drops": drops[:TOP], "biggest_rises": rises[:5],
            "span_hours": round(span.total_seconds() / 3600, 1)}


SECTIONS = (("outbound_sms", "wholesale", "/wholesale/messages/"), ("inbound_sms", "sms", "/sms/records/"),
            ("calls", "voice", "/voice/cdrs/"))


def traffic_changes(ctx, period="today", hours=None, what=None):
    """Per route: traffic now vs the same span the day before and a week earlier. Biggest drops first."""
    from .tools import ToolError
    start, end, label = _window(ctx, period, hours)
    out = {"period": label, "compared_with": "the same hours the day before, and the same hours a week earlier",
           "note": "Volumes only (SMS counts, call minutes). For money per route use profit_summary or "
                   "voice_profit_summary. A drop vs the day before on a weekend can be normal: check week_ago too."}
    picked = [what] if what else [k for k, _, _ in SECTIONS]
    for kind, section, page in SECTIONS:
        if kind not in picked:
            continue
        if not ctx.can(section):
            if what:
                raise ToolError(f"That needs the {section.title()} section.")
            continue
        out[kind] = {**_section(kind, start, end), "page": page}
    if len(out) == 3:
        raise ToolError("This login can't see SMS, outbound SMS or calls.")
    return out
