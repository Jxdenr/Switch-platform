"""Numbers behind the dashboard: headline totals with change vs the previous period,
a traffic chart, top suppliers and clients, and the things that need attention."""
import math
from datetime import datetime, time, timedelta
from decimal import Decimal

from django.db.models import Count, Q, Sum
from django.db.models.functions import TruncDate, TruncHour
from django.utils import timezone

from sms.models import Message
from voice.models import Call

PERIODS = [("today", "Today"), ("7d", "Last 7 days"), ("30d", "Last 30 days"), ("month", "This month"),
           ("lastmonth", "Last month")]
# SMS and voice are never added together on screen (Jaden, 2026-12-21): 49,000 SMS next to 500 calls reads as
# nonsense. Pages pick one or the other; "all" stays in the functions below only for the AI assistant's lookups.
CHANNELS = [("sms", "SMS"), ("voice", "Voice")]
ZERO = Decimal(0)


def period_bounds(key):
    tz = timezone.get_current_timezone()
    today = timezone.localdate()
    day = lambda d: timezone.make_aware(datetime.combine(d, time.min), tz)  # noqa: E731
    now = timezone.now()
    if key == "today":
        start, end = day(today), now
    elif key == "30d":
        start, end = day(today - timedelta(days=29)), now
    elif key == "month":
        start, end = day(today.replace(day=1)), now
    elif key == "lastmonth":
        first_this = today.replace(day=1)
        start, end = day((first_this - timedelta(days=1)).replace(day=1)), day(first_this)
    else:
        start, end = day(today - timedelta(days=6)), now
    prev = (start - (end - start), start)
    return start, end, prev


def get_period(get):
    """The dashboard's period from the link: a quick choice or ?period=custom&from=…&to=… (core.periods)."""
    from .periods import resolve
    return resolve(get, PERIODS, "7d", period_bounds)


# Above this many days a chart shows one bar per week, so bars stay readable on long custom ranges.
MAX_DAILY_BARS = 62


def by_week(points):
    """Daily points folded into weeks of 7 days, keyed by each week's first day."""
    out = []
    for i in range(0, len(points), 7):
        chunk = points[i:i + 7]
        out.append((chunk[0][0], sum((p[1] for p in chunk), ZERO), sum((p[2] for p in chunk), ZERO)))
    return out


def _sms(start, end, client=None, currency=None):
    qs = Message.objects.filter(received_at__gte=start, received_at__lt=end).exclude(
        status__in=[Message.NO_ROUTE, Message.BLOCKED])
    if currency:
        qs = qs.filter(currency=currency)
    return qs.filter(client=client) if client else qs


def _calls(start, end, client=None, currency=None):
    qs = Call.objects.filter(start_stamp__gte=start, start_stamp__lt=end, client__isnull=False)
    if currency:
        qs = qs.filter(currency=currency)
    return qs.filter(client=client) if client else qs


def currencies(start, end, channel, client=None):
    """[(code, due_in, due_out)] for every currency with traffic, biggest first. Amounts in different
    currencies are never added together; the dashboard headlines the biggest and lists the rest."""
    acc = {}
    amount = "rate_out" if client else "rate_in"
    if channel in ("all", "sms"):
        for r in _sms(start, end, client).values("currency").annotate(i=Sum("rate_in"), o=Sum("rate_out")):
            x = acc.setdefault(r["currency"] or "", [ZERO, ZERO])
            x[0] += r["i"] or ZERO
            x[1] += r["o"] or ZERO
    if channel in ("all", "voice"):
        for r in _calls(start, end, client).values("currency").annotate(i=Sum("due_in"), o=Sum("due_out")):
            x = acc.setdefault(r["currency"] or "", [ZERO, ZERO])
            x[0] += r["i"] or ZERO
            x[1] += r["o"] or ZERO
    key = (lambda kv: kv[1][1]) if amount == "rate_out" else (lambda kv: kv[1][0])
    return [(k, i, o) for k, (i, o) in sorted(acc.items(), key=key, reverse=True)]


def pick_channel(asked, has_sms, has_voice):
    """The channel a page shows: the one asked for, else SMS, else Voice when there is only voice."""
    if asked in ("sms", "voice"):
        return asked
    return "voice" if has_voice and not has_sms else "sms"


def main_currency(start, end, channel, client=None):
    from django.conf import settings
    from wholesale.models import wholesale_currency
    rows = currencies(start, end, channel, client)
    return rows[0][0] if rows else wholesale_currency() or getattr(settings, "DEFAULT_CURRENCY", "GBP")


def delivery(start, end, channel, client=None):
    """How much routed traffic actually reached the client: SMS delivered %, voice ASR and ACD."""
    d = {}
    if channel in ("all", "sms"):
        a = _sms(start, end, client).aggregate(n=Count("pk"), ok=Count("pk", filter=Q(status=Message.FORWARDED)),
                                               bad=Count("pk", filter=Q(status=Message.FAILED)))
        d["sms_total"], d["sms_ok"], d["sms_failed"] = a["n"], a["ok"], a["bad"]
        d["sms_pct"] = (a["ok"] / a["n"] * 100) if a["n"] else None
    if channel in ("all", "voice"):
        a = _calls(start, end, client).aggregate(n=Count("pk"), ans=Count("pk", filter=Q(answer_stamp__isnull=False)),
                                                 dur=Sum("duration", filter=Q(answer_stamp__isnull=False)))
        d["calls"], d["answered"] = a["n"], a["ans"]
        d["asr"] = (a["ans"] / a["n"] * 100) if a["n"] else None
        d["acd"] = ((a["dur"] or 0) / a["ans"]) if a["ans"] else None
    return d


def unrouted(start, end, channel):
    """Traffic that arrived for numbers with no client, or was blocked: money left on the table."""
    u = {"sms": 0, "blocked": 0, "calls": 0}
    if channel in ("all", "sms"):
        a = Message.objects.filter(received_at__gte=start, received_at__lt=end).aggregate(
            n=Count("pk", filter=Q(status=Message.NO_ROUTE)), b=Count("pk", filter=Q(status=Message.BLOCKED)))
        u["sms"], u["blocked"] = a["n"], a["b"]
    if channel in ("all", "voice"):
        u["calls"] = Call.objects.filter(start_stamp__gte=start, start_stamp__lt=end, client__isnull=True).count()
    u["total"] = u["sms"] + u["calls"]
    return u


def totals(start, end, channel, client=None, currency=None):
    t = {"sms": 0, "minutes": ZERO, "calls": 0, "due_in": ZERO, "due_out": ZERO}
    if channel in ("all", "sms"):
        a = _sms(start, end, client, currency).aggregate(n=Count("pk"), i=Sum("rate_in"), o=Sum("rate_out"))
        t["sms"] = a["n"]
        t["due_in"] += a["i"] or ZERO
        t["due_out"] += a["o"] or ZERO
    if channel in ("all", "voice"):
        a = _calls(start, end, client, currency).aggregate(n=Count("pk"), s=Sum("billable_seconds"), i=Sum("due_in"),
                                                 o=Sum("due_out"))
        t["calls"] = a["n"]
        t["minutes"] = Decimal(a["s"] or 0) / 60
        t["due_in"] += a["i"] or ZERO
        t["due_out"] += a["o"] or ZERO
    t["margin"] = t["due_in"] - t["due_out"]
    t["margin_pct"] = (t["margin"] / t["due_in"] * 100) if t["due_in"] else ZERO
    return t


def change(now, before):
    if not before:
        return None
    return float((Decimal(now) - Decimal(before)) / Decimal(before) * 100)


def series(start, end, channel, hourly, client=None, currency=None):
    """[(bucket start, due_in, due_out)] with empty buckets filled in."""
    trunc_s = TruncHour("received_at") if hourly else TruncDate("received_at")
    trunc_c = TruncHour("start_stamp") if hourly else TruncDate("start_stamp")
    acc = {}
    if channel in ("all", "sms"):
        for r in _sms(start, end, client, currency).annotate(b=trunc_s).values("b").annotate(i=Sum("rate_in"),
                                                                                    o=Sum("rate_out")):
            x = acc.setdefault(_key(r["b"], hourly), [ZERO, ZERO])
            x[0] += r["i"] or ZERO
            x[1] += r["o"] or ZERO
    if channel in ("all", "voice"):
        for r in _calls(start, end, client, currency).annotate(b=trunc_c).values("b").annotate(i=Sum("due_in"),
                                                                                      o=Sum("due_out")):
            x = acc.setdefault(_key(r["b"], hourly), [ZERO, ZERO])
            x[0] += r["i"] or ZERO
            x[1] += r["o"] or ZERO
    out, cur = [], timezone.localtime(start)
    step = timedelta(hours=1) if hourly else timedelta(days=1)
    while cur < end:
        k = _key(cur, hourly)
        i, o = acc.get(k, [ZERO, ZERO])
        out.append((k, i, o))
        cur += step
    return out


def _key(v, hourly):
    if isinstance(v, datetime):
        v = timezone.localtime(v) if timezone.is_aware(v) else v
        return v.replace(minute=0, second=0, microsecond=0, tzinfo=None) if hourly else v.date()
    return v


def _nice_step(top, lines=3):
    """A round step (1, 2, 2.5 or 5 x 10^n) so about `lines` gridlines cover `top`."""
    raw = top / lines
    mag = 10 ** math.floor(math.log10(raw))
    for m in (1, 2, 2.5, 5, 10):
        if raw <= m * mag:
            return m * mag
    return 10 * mag


def _smooth(xy):
    """SVG path through the points as a smooth curve that never overshoots (monotone cubic, Fritsch-Carlson),
    so a wave never dips below zero or bulges above a peak that wasn't there."""
    n = len(xy)
    if n == 1:
        return f"M{xy[0][0]:.1f},{xy[0][1]:.1f}"
    d = [(xy[k + 1][1] - xy[k][1]) / ((xy[k + 1][0] - xy[k][0]) or 1) for k in range(n - 1)]
    m = [d[0]] + [0.0 if d[k - 1] * d[k] <= 0 else (d[k - 1] + d[k]) / 2 for k in range(1, n - 1)] + [d[-1]]
    for k in range(n - 1):
        if d[k] == 0:
            m[k] = m[k + 1] = 0.0
            continue
        a, b = m[k] / d[k], m[k + 1] / d[k]
        h = a * a + b * b
        if h > 9:
            t = 3 / math.sqrt(h)
            m[k], m[k + 1] = t * a * d[k], t * b * d[k]
    out = [f"M{xy[0][0]:.1f},{xy[0][1]:.1f}"]
    for k in range(n - 1):
        (x0, y0), (x1, y1) = xy[k], xy[k + 1]
        dx = (x1 - x0) / 3
        out.append(f"C{x0 + dx:.1f},{y0 + m[k] * dx:.1f} {x1 - dx:.1f},{y1 - m[k + 1] * dx:.1f} {x1:.1f},{y1:.1f}")
    return "".join(out)


def _reverse_curve(xy):
    """The same smooth curve walked right to left, to close the band between two curves."""
    path = _smooth(list(reversed(xy)))
    return "L" + path[1:]


def chart(points, width=560, height=200, pad_b=22, pad_l=40, pad_r=10):
    """SVG geometry for the money wave: a smooth Money in curve and a Money out curve, with the band between
    them (the margin kept) shaded. Faint gridlines with round values on the left, a few date labels below,
    and one hover point per day (or hour / week) for the tooltip."""
    if not points:
        return None
    unit = "hour" if isinstance(points[0][0], datetime) else "day"
    if unit == "day" and len(points) > MAX_DAILY_BARS:
        points, unit = by_week(points), "week"
    peak = max((max(float(i), float(o)) for _, i, o in points), default=0)
    top = peak or 1
    step = _nice_step(top)
    scale = step * math.ceil(top / step - 1e-9)
    n = len(points)
    plot_w = width - pad_l - pad_r
    plot_h = height - pad_b
    usable = plot_h - 10
    grid = []
    k = 1
    while k * step <= scale + 1e-9:
        v = k * step
        grid.append({"y": round(plot_h - v / scale * usable, 1),
                     "label": f"{v:,.0f}" if step >= 1 else f"{v:,.2f}"})
        k += 1
    gap = plot_w / (n - 1) if n > 1 else 0
    slot = plot_w / n if n == 1 else gap
    every = max(1, round(n / 6))
    pts, xy_in, xy_out = [], [], []
    for idx, (key, i, o) in enumerate(points):
        x = pad_l + (idx * gap if n > 1 else plot_w / 2)
        y_in = plot_h - float(i) / scale * usable
        y_out = plot_h - max(0.0, float(o)) / scale * usable
        xy_in.append((x, y_in))
        xy_out.append((x, y_out))
        label = key.strftime("%H:%M") if isinstance(key, datetime) else (
            "w/c " + key.strftime("%d %b") if unit == "week" else key.strftime("%d %b"))
        last = idx == n - 1
        pts.append({"x": round(x, 1), "y_in": round(y_in, 1), "y_out": round(y_out, 1), "label": label,
                    "show_label": idx % every == 0 and (last or n - 1 - idx >= every * 0.6),
                    "anchor": "start" if idx == 0 and n > 1 else ("end" if last and n > 1 else "middle"),
                    "due_in": i, "due_out": o, "margin": i - o,
                    "slot_x": round(max(pad_l, x - slot / 2), 1),
                    "slot_w": round(min(x + slot / 2, width - pad_r) - max(pad_l, x - slot / 2), 1) if n > 1 else plot_w})
    full_in = line_in = _smooth(xy_in)
    full_out = line_out = _smooth(xy_out)
    x0, x1 = xy_in[0][0], xy_in[-1][0]
    # Today (or this hour / week) isn't over yet, so its low figure isn't a drop: draw that last piece dashed.
    partial = n > 1 and _unfinished(points[-1][0], unit)
    tail_in = tail_out = ""
    if partial:
        pts[-1]["tip"] = pts[-1]["label"] + (" (so far)" if unit == "day" else " (not over yet)")
        line_in, tail_in = _split_tail(line_in, xy_in)
        line_out, tail_out = _split_tail(line_out, xy_out)
    return {"points": pts, "unit": unit, "w": width, "h": height, "base": plot_h, "top": top,
            "ly": height - 5, "grid": grid, "pad_l": pad_l, "gx": pad_l - 6, "right": width - pad_r,
            "line_in": line_in, "line_out": line_out, "single": n == 1,
            "partial": partial, "empty": peak == 0, "tail_in": tail_in, "tail_out": tail_out,
            "area_in": f"{full_in}L{x1:.1f},{plot_h}L{x0:.1f},{plot_h}Z",
            "area_out": f"{full_out}L{x1:.1f},{plot_h}L{x0:.1f},{plot_h}Z",
            "band": f"{full_in}{_reverse_curve(xy_out)}Z"}


def _unfinished(key, unit):
    """True when the last bucket is still running (today, this hour, or this week)."""
    now = timezone.localtime()
    if unit == "hour":
        return key == now.replace(minute=0, second=0, microsecond=0, tzinfo=None)
    if unit == "week":
        return key <= now.date() < key + timedelta(days=7)
    return key == now.date()


def _split_tail(path, xy):
    """Split a smooth path into everything but the last piece, and the last piece on its own (with its own M)."""
    cut = path.rindex("C")
    x, y = xy[-2]
    return path[:cut], f"M{x:.1f},{y:.1f}" + path[cut:]


# Donut slice colours, in a fixed order (validated categorical palette: blue, orange, aqua, yellow, magenta).
# "Others" is always the neutral grey. Each colourway steps them for its own surface in theme.css.
SLICES = 5


def volume_split(start, end, channel, field):
    """Traffic volume per supplier (field='supplier') or client (field='client') for the donut: the five
    biggest plus everyone else as "Others". Volume is SMS, or minutes when only voice is shown, never both
    added together. Counts every currency (volume isn't money)."""
    unit = "min" if channel == "voice" else "SMS"
    rows = {}
    if unit == "SMS":
        for r in _sms(start, end).exclude(**{f"{field}__isnull": True}).values(f"{field}_id", f"{field}__title") \
                .annotate(n=Count("pk")):
            rows[r[f"{field}_id"]] = {"id": r[f"{field}_id"], "title": r[f"{field}__title"], "v": float(r["n"])}
    else:
        for r in _calls(start, end).exclude(**{f"{field}__isnull": True}).values(f"{field}_id", f"{field}__title") \
                .annotate(s=Sum("billable_seconds")):
            rows[r[f"{field}_id"]] = {"id": r[f"{field}_id"], "title": r[f"{field}__title"], "v": (r["s"] or 0) / 60}
    ranked = sorted((r for r in rows.values() if r["v"] > 0), key=lambda r: r["v"], reverse=True)
    total = sum(r["v"] for r in ranked)
    if not total:
        return {"unit": unit, "total": 0, "slices": []}
    head, rest = ranked[:SLICES], ranked[SLICES:]
    if len(rest) == 1:  # one leftover reads better by name than as "Others"
        head, rest = ranked[:SLICES + 1], []
    slices = [dict(r, slot=str(k + 1)) for k, r in enumerate(head)]
    if rest:
        slices.append({"id": None, "title": f"Others ({len(rest)})", "v": sum(r["v"] for r in rest), "slot": "x"})
    # Ring geometry: circumference 100 so dash lengths are percentages; a small gap between slices.
    off, gap = 0.0, (0.6 if len(slices) > 1 else 0)
    for s in slices:
        s["pct"] = s["v"] / total * 100
        s["dash"] = round(max(s["pct"] - gap, 0.2), 2)
        s["offset"] = round(25 - off, 2)  # start at 12 o'clock
        off += s["pct"]
    return {"unit": unit, "total": total, "slices": slices}


def top_accounts(start, end, channel, field, currency=None):
    """Top 5 suppliers (field='supplier', by due in) or clients (field='client', by due out)."""
    rows = {}
    amount_s, amount_c = ("rate_in", "due_in") if field == "supplier" else ("rate_out", "due_out")
    if channel in ("all", "sms"):
        for r in _sms(start, end, currency=currency).exclude(**{f"{field}__isnull": True}).values(f"{field}_id", f"{field}__title") \
                .annotate(n=Count("pk"), a=Sum(amount_s)):
            x = rows.setdefault(r[f"{field}_id"], {"id": r[f"{field}_id"], "title": r[f"{field}__title"], "sms": 0,
                                                   "minutes": ZERO, "amount": ZERO})
            x["sms"] += r["n"]
            x["amount"] += r["a"] or ZERO
    if channel in ("all", "voice"):
        for r in _calls(start, end, currency=currency).exclude(**{f"{field}__isnull": True}).values(f"{field}_id", f"{field}__title") \
                .annotate(s=Sum("billable_seconds"), a=Sum(amount_c)):
            x = rows.setdefault(r[f"{field}_id"], {"id": r[f"{field}_id"], "title": r[f"{field}__title"], "sms": 0,
                                                   "minutes": ZERO, "amount": ZERO})
            x["minutes"] += Decimal(r["s"] or 0) / 60
            x["amount"] += r["a"] or ZERO
    out = sorted(rows.values(), key=lambda x: x["amount"], reverse=True)[:5]
    biggest = out[0]["amount"] if out and out[0]["amount"] else 1
    for x in out:
        x["share"] = float(x["amount"] / biggest * 100)
    return out
