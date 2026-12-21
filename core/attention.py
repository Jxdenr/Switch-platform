"""The dashboard's "Needs attention" box: only real problems, most serious first.

What counts (Jaden, 2026-12-16): connections down, errors, routes losing money, and traffic that has
dropped. Numbers allocated and other "how full is it" figures are not problems and don't go here.

A drop must show against both comparisons that were busy enough to judge (see _drop_items).

Every check looks at a rolling 24 hours (not "today so far"), so the box reads the same at 1 AM as
at 6 PM:
  now        = the last 24 hours
  day before = the 24 hours before that
  week ago   = the same 24 hours one week earlier

Each item is a dict: level ("bad" or "warn"), kind, title, detail, href (where to fix it), and for a
loss the route key that "Loss is intentional" saves (monitor.IntentionalLoss).
Read-only: nothing here changes routing or rates.
"""
from datetime import timedelta
from decimal import Decimal

from django.db.models import Count, Q, Sum
from django.utils import timezone

from crm.models import Account
from sms.models import Message
from voice.models import Call
from wholesale.models import OutboundMessage as OM

ZERO = Decimal(0)
DAY = timedelta(hours=24)
# Errors: flag failures only when at least MIN_ERRORS happened AND either the rate is at least
# SPIKE_FACTOR times the week's normal rate, or at least HIGH_RATE of the traffic. A steady trickle
# that is normal for this portal is not a problem worth a line.
MIN_ERRORS = 5
SPIKE_FACTOR = 2
HIGH_RATE = 0.10
OUT_FAILED = [OM.UNDELIVERED, OM.EXPIRED, OM.REJECTED]


def windows(now=None):
    now = now or timezone.now()
    return {"now": (now - DAY, now), "day": (now - 2 * DAY, now - DAY),
            "week": (now - 7 * DAY - DAY, now - 7 * DAY), "seven": (now - 8 * DAY, now - DAY)}


# ---------- binds ----------

BIND_KINDS = (("smpp_user", "SmppUser", "their login to us"), ("smsc", "Smsc", "our bind to their SMSC"),
              ("client_smsc", "ClientSmsc", "our bind to their server"), ("vendor_bind", "VendorBind", "our outbound bind"))
# More binds down than this are shown as one line, so a bad night doesn't push everything else off the box.
GROUP_BINDS_OVER = 3


def binds_down():
    """[(watch key, bind, what it is)] for every connection that is switched on but not connected."""
    from crm import models as crm
    from wholesale import models as ws
    out = []
    for kind, name, what in BIND_KINDS:
        model = getattr(crm, name, None) or getattr(ws, name)
        out += [(f"{kind}:{b.pk}", b, what) for b in model.objects.filter(enabled=True, bound=False).select_related("account")]
    return out


def _bind_items():
    from monitor.models import Watch
    down = binds_down()
    if not down:
        return []
    ever = set(Watch.objects.filter(key__in=[k for k, _, _ in down], ever_up=True).values_list("key", flat=True))
    rows = [(k in ever, b, what) for k, b, what in down]
    rows.sort(key=lambda r: not r[0])  # ones that have worked before (real drops) first
    if len(rows) > GROUP_BINDS_OVER:
        dropped = sum(1 for r in rows if r[0])
        names = ", ".join(f"{b.account} · {b.title}" for _, b, _ in rows[:4]) + (", …" if len(rows) > 4 else "")
        return [{"level": "bad" if dropped else "warn", "kind": "bind", "title": f"{len(rows)} connections down",
                 "detail": (f"{dropped} of them worked before and dropped. " if dropped else
                            "None of them has connected yet. ") + names,
                 "href": "/binds/", "fix": "See all"}]
    out = []
    for worked, b, what in rows:
        out.append({"level": "bad" if worked else "warn", "kind": "bind",
                    "title": f"{b.account} · {b.title} is {'down' if worked else 'not connected yet'}",
                    "detail": (f"This connection ({what}) is switched on but not connected, so no traffic can pass "
                               "on it." if worked else
                               f"This connection ({what}) is switched on but has never connected. Check the "
                               "address, login and that the other side has whitelisted our IP."),
                    "href": f"/accounts/{b.account_id}/", "fix": "Open connection"})
    return out


# ---------- errors ----------

def _rate(bad, total):
    return bad / total if total else 0.0


def _error_items(w, sms=True, outbound=True, voice=False, user=None):
    out = []
    s, e = w["now"]
    ws, we = w["seven"]
    if sms:
        out += _sms_errors(s, e, ws, we)
    if outbound:
        out += _outbound_errors(s, e, ws, we)
    if voice:
        out += _voice_errors(s, e, ws, we, user)
    return out


def _voice_errors(s, e, ws, we, user=None):
    from urllib.parse import urlencode
    from core.access import client_account
    from voice.attention import eligible_calls, refused_calls

    calls = Call.objects.all()
    if user is not None:
        account = client_account(user)
        if account:
            calls = calls.filter(client=account)

    def counts(start, end):
        window = eligible_calls(calls.filter(start_stamp__gte=start, start_stamp__lt=end))
        return {"n": window.count(), "bad": refused_calls(window).count()}

    query = urlencode({"refused": "1", "range_start": s.isoformat(), "range_end": e.isoformat()})
    return _error_item(counts(s, e), counts(ws, we), "calls we refused or couldn't connect",
                       "Calls reached us but we sent them back or could not connect them. "
                       "The reason is on each call record.", f"/voice/cdrs/?{query}", fix="See calls")


def _sms_errors(s, e, ws, we):
    a = Message.objects.filter(received_at__gte=s, received_at__lt=e, client__isnull=False).aggregate(
        n=Count("pk"), bad=Count("pk", filter=Q(status=Message.FAILED)))
    b = Message.objects.filter(received_at__gte=ws, received_at__lt=we, client__isnull=False).aggregate(
        n=Count("pk"), bad=Count("pk", filter=Q(status=Message.FAILED)))
    return _error_item(a, b, "SMS we couldn't deliver to clients",
                       "Usually the client's connection was down or it answered with an error. We retry automatically.",
                       "/sms/records/?status=failed")


def _outbound_errors(s, e, ws, we):
    out = []
    a = OM.objects.filter(created_at__gte=s, created_at__lt=e, test=False).exclude(status=OM.REFUSED).aggregate(
        n=Count("pk"), bad=Count("pk", filter=Q(status__in=OUT_FAILED)))
    b = OM.objects.filter(created_at__gte=ws, created_at__lt=we, test=False).exclude(status=OM.REFUSED).aggregate(
        n=Count("pk"), bad=Count("pk", filter=Q(status__in=OUT_FAILED)))
    out += _error_item(a, b, "outbound SMS that failed",
                       "Clients answered undelivered, expired or rejected. The receipt code on each one says why.",
                       "/wholesale/messages/?status=undelivered")
    a = OM.objects.filter(created_at__gte=s, created_at__lt=e, test=False).aggregate(
        n=Count("pk"), bad=Count("pk", filter=Q(status=OM.REFUSED)))
    b = OM.objects.filter(created_at__gte=ws, created_at__lt=we, test=False).aggregate(
        n=Count("pk"), bad=Count("pk", filter=Q(status=OM.REFUSED)))
    out += _error_item(a, b, "outbound SMS refused by us",
                       "We turned these away before sending: no route, no balance, a block rule or a limit. "
                       "The reason is on each message.", "/wholesale/messages/?status=refused", fix="See why")
    return out


def _error_item(now, week, title, detail, href, fix="See them"):
    n, bad = now["n"] or 0, now["bad"] or 0
    if bad < MIN_ERRORS:
        return []
    r, normal = _rate(bad, n), _rate(week["bad"] or 0, week["n"] or 0)
    spike = r >= max(normal * SPIKE_FACTOR, 0.01) and normal < r
    if not spike and r < HIGH_RATE:
        return []
    pct = f"{r * 100:.0f}%" if r >= 0.01 else "under 1%"
    usual = f"usually {normal * 100:.0f}%" if normal >= 0.01 else "usually almost none"
    return [{"level": "bad" if spike else "warn", "kind": "error",
             "title": f"{bad:,} {title}" + (" (higher than usual)" if spike else ""),
             "detail": f"{pct} of the last 24 hours' traffic, {usual}. {detail}", "href": href, "fix": fix}]


# ---------- losses ----------

def _muted():
    from monitor.models import IntentionalLoss
    return {m.key() for m in IntentionalLoss.objects.all()}


def _loss_items(w):
    s, e = w["now"]
    muted = _muted()
    rows = []
    for r in (Message.objects.filter(received_at__gte=s, received_at__lt=e, client__isnull=False, supplier__isnull=False)
              .values("supplier_id", "client_id", "currency").annotate(n=Count("pk"), i=Sum("rate_in"), o=Sum("rate_out"))):
        rows.append(("sms", r["supplier_id"], r["client_id"], None, r["currency"], r["n"], "SMS", r["i"], r["o"]))
    for r in (Call.objects.filter(start_stamp__gte=s, start_stamp__lt=e, client__isnull=False, supplier__isnull=False)
              .values("supplier_id", "client_id", "currency")
              .annotate(n=Count("pk"), i=Sum("due_in"), o=Sum("due_out"))):
        rows.append(("voice", r["supplier_id"], r["client_id"], None, r["currency"], r["n"], "calls", r["i"], r["o"]))
    for r in (OM.objects.filter(created_at__gte=s, created_at__lt=e, test=False, vendor__isnull=False)
              .exclude(status=OM.REFUSED).values("customer_id", "vendor_id", "country_id")
              .annotate(n=Count("pk"), i=Sum("charged"), o=Sum("buy_rate"))):
        rows.append(("outbound", r["customer_id"], r["vendor_id"], r["country_id"], _out_cur(), r["n"], "SMS",
                     r["i"], r["o"]))
    losing = [x for x in rows if (x[8] or ZERO) > (x[7] or ZERO) and (x[0], x[1], x[2], x[3]) not in muted]
    if not losing:
        return []
    names = {a.pk: str(a) for a in Account.objects.filter(pk__in={x[1] for x in losing} | {x[2] for x in losing})}
    from core.models import Country
    countries = {c.pk: str(c) for c in Country.objects.filter(pk__in={x[3] for x in losing if x[3]})}
    out = []
    for ch, sup, cli, ctry, cur, n, unit, i, o in sorted(losing, key=lambda x: (x[7] or ZERO) - (x[8] or ZERO)):
        lost = (o or ZERO) - (i or ZERO)
        where = f" to {countries.get(ctry, 'unknown country')}" if ctry else ""
        what = {"sms": "SMS to our numbers", "voice": "Calls", "outbound": "Outbound SMS"}[ch]
        href = (f"/wholesale/profit/?supplier={sup}&country={ctry}" if ch == "outbound" and ctry
                else "/wholesale/profit/" if ch == "outbound" else f"/accounts/{cli}/")
        out.append({
            "level": "warn", "kind": "loss",
            "title": f"{names.get(sup, '?')} → {names.get(cli, '?')}{where} is losing money",
            "detail": f"{what}: {n:,} {unit} in the last 24 hours. Money out is {lost:,.2f} {cur} more than money in. "
                      f"If you run this route at a loss on purpose, mark it and we'll stop flagging it.",
            "href": href, "fix": "Check rates",
            "mute": {"channel": ch, "supplier": sup, "client": cli, "country": ctry or ""}})
    return out


def _out_cur():
    from wholesale.models import wholesale_currency
    return wholesale_currency() or ""


# ---------- traffic drops ----------

def _volumes(win, side):
    """{(account_id, unit): volume} for one window. side: 'supplier' (sends to us) or 'client' (we send to).
    unit 'sms' counts SMS (to our numbers and outbound together), 'min' counts billed voice minutes."""
    s, e = win
    vol = {}
    in_field = "supplier_id" if side == "supplier" else "client_id"
    for r in (Message.objects.filter(received_at__gte=s, received_at__lt=e).exclude(**{in_field: None})
              .values(in_field).annotate(n=Count("pk"))):
        vol[(r[in_field], "sms")] = vol.get((r[in_field], "sms"), 0) + r["n"]
    out_field = "customer_id" if side == "supplier" else "vendor_id"
    for r in (OM.objects.filter(created_at__gte=s, created_at__lt=e, test=False).exclude(**{out_field: None})
              .values(out_field).annotate(n=Count("pk"))):
        vol[(r[out_field], "sms")] = vol.get((r[out_field], "sms"), 0) + r["n"]
    for r in (Call.objects.filter(start_stamp__gte=s, start_stamp__lt=e).exclude(**{in_field: None})
              .values(in_field).annotate(sec=Sum("billable_seconds"))):
        vol[(r[in_field], "min")] = vol.get((r[in_field], "min"), 0) + (r["sec"] or 0) / 60
    return vol


def _drop(now, before, pct, floor):
    """Percent drop from `before` to `now`, or None when it's not a flaggable drop."""
    if before < floor or before <= 0:
        return None
    d = (before - now) / before * 100
    return d if d >= pct else None


def _drop_items(w, cfg, user=None):
    from monitor.watches import for_user, percent_for
    rules = for_user(user)
    pct, floors = cfg.drop_percent, {"sms": cfg.drop_min_sms, "min": cfg.drop_min_minutes}
    out = []
    for side, word in (("supplier", "Supplier"), ("client", "Client")):
        now, day, week = (_volumes(w[k], side) for k in ("now", "day", "week"))
        found = []
        for key in set(day) | set(week):
            acc, unit = key
            n, d, wk = now.get(key, 0), day.get(key, 0), week.get(key, 0)
            p = percent_for(rules, pct, accounts=(acc,))  # this login's own "tell me if it drops X%"
            dd, dw = _drop(n, d, p, floors[unit]), _drop(n, wk, p, floors[unit])
            # Both comparisons must agree (Jaden, 2026-12-21): when the day before AND the same day last
            # week were busy enough to judge, it's only a drop if it's down on both, so a normal quiet
            # weekend that matches last weekend isn't flagged. One that was too quiet doesn't count.
            fl = floors[unit]
            if (d >= fl and dd is None) or (wk >= fl and dw is None) or (dd is None and dw is None):
                continue
            found.append((acc, unit, n, d, wk, dd, dw))
        if not found:
            continue
        names = {a.pk: str(a) for a in Account.objects.filter(pk__in={f[0] for f in found})}
        for acc, unit, n, d, wk, dd, dw in found:
            u = "SMS" if unit == "sms" else "minutes"
            fmt = (lambda v: f"{v:,.0f}")  # noqa: E731
            parts = []
            if dd is not None:
                parts.append(f"down {dd:.0f}% on the day before ({fmt(d)})")
            if dw is not None:
                parts.append(f"down {dw:.0f}% on the same day last week ({fmt(wk)})")
            stopped = n == 0
            what = "calls" if unit == "min" else "SMS"
            out.append({
                "level": "bad" if stopped else "warn", "kind": "drop", "lost": max(d, wk) - n,
                "title": f"{names.get(acc, '?')} ({word}): {what} {'stopped' if stopped else 'dropped'}",
                "detail": f"{fmt(n)} {u} in the last 24 hours, " + " and ".join(parts) + ". "
                          + ("Check their connection and whether they've moved traffic elsewhere."
                             if side == "supplier" else "Check their connection and the routes that send to them."),
                "href": f"/accounts/{acc}/", "fix": "Open company"})
    out.sort(key=lambda x: -x["lost"])
    return out


# ---------- all together ----------

ORDER = {"bind": 0, "drop": 1, "error": 2, "loss": 3}


def items(user, see, now=None):
    """Every current problem this login may see, most serious first."""
    from core.access import can
    from monitor.models import AlertSettings
    from core.tenancy import current_id
    from core.models import Tenant
    w = windows(now)
    tenant = Tenant.objects.filter(pk=current_id()).first()
    cfg = AlertSettings.for_tenant(tenant) if tenant else AlertSettings()
    out = []
    if can(user, "customers"):
        out += _bind_items()
    if see.get("customers") or see.get("sms") or see.get("wholesale") or see.get("voice"):
        drops = _drop_items(w, cfg, user)
        if not (see.get("customers") or see.get("money")):
            # The company page is closed to this login: point at a traffic page it can open instead.
            other = next((u for k, u in (("sms", "/sms/records/"), ("voice", "/voice/cdrs/"),
                                          ("wholesale", "/wholesale/")) if see.get(k)), "/")
            for d in drops:
                d["href"], d["fix"] = other, "See traffic"
        out += drops
    if see.get("sms") or see.get("wholesale") or see.get("voice"):
        out += _error_items(w, sms=bool(see.get("sms")), outbound=bool(see.get("wholesale")),
                            voice=bool(see.get("voice")), user=user)
    if see.get("money"):
        out += _loss_items(w)
    out.sort(key=lambda x: (x["level"] != "bad", ORDER[x["kind"]]))
    return out
