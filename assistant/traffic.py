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


def _rules():
    """The portal's own "what counts as a drop" settings (Alerts page), shared with Needs attention."""
    from core.models import Tenant
    from core.tenancy import current_id
    from monitor.models import AlertSettings
    tenant = Tenant.objects.filter(pk=current_id()).first()
    cfg = AlertSettings.for_tenant(tenant) if tenant else AlertSettings()
    return cfg.drop_percent, cfg.drop_min_sms, cfg.drop_min_minutes


def _verdict(n, d, w, pct, floor):
    """Is this a real drop? Same-hours comparisons only. A comparison counts when its volume is at least
    `floor`; every comparison that counts must show a drop of `pct`% or more (so a quiet Sunday vs a busy
    Saturday isn't a drop if it matches last Sunday). Small routes are 'too small to judge'."""
    usable = [b for b in (d, w) if b >= floor and b > 0]
    if not usable:
        return "too small to judge"
    if all((b - n) / b * 100 >= pct for b in usable):
        return "stopped" if n == 0 else "real drop"
    if all((n - b) / b * 100 >= pct for b in usable):
        return "real rise"
    return "normal variation"


def _names(keys):
    from core.models import Country
    from crm.models import Account
    acc = {a.pk: a.title for a in Account.objects.filter(pk__in={k for s, _, c in keys for k in (s, c) if k})}
    cty = {c.pk: c.name for c in Country.objects.filter(pk__in={k[1] for k in keys if k[1]})}
    return acc, cty


def _section(kind, start, end, user=None):
    span = end - start
    now = _counts(kind, start, end)
    day = _counts(kind, start - timedelta(days=1), end - timedelta(days=1))
    week = _counts(kind, start - timedelta(days=7), end - timedelta(days=7))
    keys = set(now) | set(day) | set(week)
    acc, cty = _names(keys)
    unit = "minutes" if kind == "calls" else "SMS"
    pct, min_sms, min_minutes = _rules()
    from monitor.watches import for_user, percent_for
    mine = for_user(user)
    # The floors are per day; a 3-hour window needs a proportionally smaller baseline (never under 10).
    floor = max(10, round((min_minutes if kind == "calls" else min_sms) * span.total_seconds() / 86400))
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
                     "pct_vs_week_ago": _pct(n, w),
                     "verdict": _verdict(n, d, w, percent_for(mine, pct, accounts=(s, cl), country=c), floor)})
        # Nothing now but something on either earlier day. (It used to look only at the day before, so a route
        # that also sent nothing yesterday showed verdict "stopped" next to stopped: false.)
        rows[-1]["stopped"] = n == 0 and (d > 0 or w > 0)
    real = sorted((r for r in rows if r["verdict"] in ("real drop", "stopped")),
                  key=lambda r: min(r["now"] - r["day_before"], r["now"] - r["week_ago"]))
    drops = sorted((r for r in rows if r["change_vs_day_before"] < 0), key=lambda r: r["change_vs_day_before"])
    rises = sorted((r for r in rows if r["change_vs_day_before"] > 0), key=lambda r: -r["change_vs_day_before"])
    tot = lambda m: round(sum(m.values()), 1)  # noqa: E731
    return {"unit": unit, "total_now": tot(now), "total_day_before": tot(day), "total_week_ago": tot(week),
            "pct_vs_day_before": _pct(tot(now), tot(day)), "routes_compared": len(rows),
            "real_drops": real[:TOP], "biggest_drops": drops[:TOP], "biggest_rises": rises[:5],
            "rule": ("This login's own thresholds apply where set (my_drop_alerts). " if mine else "")
                    + f"A real drop = down {pct}% or more against BOTH the same hours the day before and the same "
                    f"hours a week earlier (whichever had at least {floor:,} {unit}); smaller routes are too small "
                    f"to judge. Set on Alerts (Flag a drop of / Only when it usually sends at least).",
            "span_hours": round(span.total_seconds() / 3600, 1)}


SECTIONS = (("outbound_sms", "wholesale", "/wholesale/messages/"), ("inbound_sms", "sms", "/sms/records/"),
            ("calls", "voice", "/voice/cdrs/"))


def traffic_changes(ctx, period="today", hours=None, what=None):
    """Per route: traffic now vs the same span the day before and a week earlier. Biggest drops first."""
    from .tools import ToolError
    start, end, label = _window(ctx, period, hours)
    out = {"period": label, "compared_with": "the same hours the day before, and the same hours a week earlier",
           "note": "Volumes only (SMS counts, call minutes). For money per route use profit_summary or "
                   "voice_profit_summary. Only call something a drop when its verdict is 'real drop' or 'stopped' "
                   "(real_drops); 'normal variation' and 'too small to judge' are not problems, say so if asked."}
    picked = [what] if what else [k for k, _, _ in SECTIONS]
    for kind, section, page in SECTIONS:
        if kind not in picked:
            continue
        if not ctx.can(section):
            if what:
                raise ToolError(f"That needs the {section.title()} section.")
            continue
        out[kind] = {**_section(kind, start, end, ctx.user), "page": page}
    if len(out) == 3:
        raise ToolError("This login can't see SMS, outbound SMS or calls.")
    return out
