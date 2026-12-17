"""Look-ups so AI help can see every page of the portal the login can see (Jaden, 2026-12-17: "the AI should
be able to see anything in the portal").

Each one reads what a page shows, through the same code the page uses where there is a shared helper, and
is limited the same way the page is: by section, Money, or owner only. All read-only. Phone numbers are
partly hidden as in the other look-ups; passwords, tokens and API keys are never returned.
"""
from datetime import timedelta
from decimal import Decimal

from django.db.models import Avg, Count, F, Q, Sum
from django.utils import timezone

MAX = 50


def _out(v):
    """Everything as plain JSON for the model: money as exact strings, dates as text, codes as their dicts."""
    from datetime import date, datetime
    if isinstance(v, Decimal):
        return str(round(v, 5))
    if isinstance(v, dict):
        return {str(k): _out(x) for k, x in v.items()}
    if isinstance(v, (list, tuple, set)):
        return [_out(x) for x in v]
    if isinstance(v, datetime):
        return _tools()._t(v)
    if isinstance(v, date):
        return str(v)
    if v is None or isinstance(v, (str, int, float, bool)):
        return v
    if hasattr(v, "as_dict"):
        return _out(v.as_dict())
    return str(v)


def _tools():
    from . import tools
    return tools


def _span(ctx, days=7, date_from=None, date_to=None):
    """(start, end, label) like the profit look-ups: the last N days (1 to 92) or whole days between two dates."""
    t = _tools()
    days, end, label = t._window(ctx, days, date_from, date_to)
    end = end or timezone.now()
    return end - timedelta(days=days), end, label or f"last {days:g} days"


def _money_off(ctx, row, keys=("due_in", "due_out", "margin", "pct", "money_in", "money_out", "money")):
    if not ctx.money:
        for k in keys:
            row.pop(k, None)
    return row


def _hide(ctx, number):
    """People's phone numbers partly hidden unless the portal lets the AI see them (Tenant.claude_private_data)."""
    n = str(number or "")
    see = getattr(ctx, "private", None)
    if see is None:
        from core.models import Tenant
        from core.tenancy import current_id
        t = Tenant.objects.filter(pk=current_id()).first()
        see = bool(t and t.claude_private_data)
    if see:
        return n
    return n[:-4] + "####" if len(n) > 6 else "####"


# ---------- dashboard ----------

def needs_attention(ctx):
    """The dashboard's Needs attention box, exactly as this login sees it."""
    from core import attention
    from core.access import can
    from core.models import SECTION_KEYS
    items = attention.items(ctx.user, {k: can(ctx.user, k) for k in SECTION_KEYS})
    keep = ("level", "kind", "title", "detail", "href")
    return _out({"page": "/", "count": len(items), "items": [{k: i.get(k) for k in keep} for i in items[:30]],
                 "note": "Empty means nothing needs attention right now." if not items else ""})


def dashboard_summary(ctx, days=7, date_from=None, date_to=None, channel="all"):
    """The dashboard's figures for a period: SMS to our numbers and calls, money in/out per currency, change on the
    period before, delivery, unrouted traffic, top Suppliers and Clients."""
    from core import dashboard as d
    start, end, label = _span(ctx, days, date_from, date_to)
    channel = channel if channel in ("all", "sms", "voice") else "all"
    prev = (start - (end - start), start)
    vol, vol_prev = d.totals(start, end, channel), d.totals(*prev, channel)
    out = {"period": label, "page": "/", "channel": channel,
           "sms_to_our_numbers": vol["sms"], "calls": vol["calls"], "minutes": round(vol["minutes"], 1),
           "sms_change_pct_vs_period_before": d.change(vol["sms"], vol_prev["sms"]),
           "minutes_change_pct_vs_period_before": d.change(vol["minutes"], vol_prev["minutes"]),
           "delivery": d.delivery(start, end, channel), "unrouted": d.unrouted(start, end, channel)}
    if ctx.money:
        money = []
        for cur, *_ in d.currencies(start, end, channel):
            now_t, before = d.totals(start, end, channel, None, cur), d.totals(*prev, channel, None, cur)
            money.append({"currency": cur, "money_in": now_t["due_in"], "money_out": now_t["due_out"],
                          "margin": now_t["margin"], "margin_pct": round(now_t["margin_pct"], 1),
                          "money_in_change_pct": d.change(now_t["due_in"], before["due_in"])})
        out["money_by_currency"] = money
        cur = money[0]["currency"] if money else None
        out["top_suppliers"] = d.top_accounts(start, end, channel, "supplier", cur)
        out["top_clients"] = d.top_accounts(start, end, channel, "client", cur)
    out["note"] = ("Numbers product only (SMS and calls to our numbers). Outbound wholesale SMS: profit_summary; "
                   "calls carried on: voice_profit_summary.")
    return _out(out)


# ---------- stats ----------

SMS_BY = {"supplier_client": ["supplier__title", "client__title", "currency"], "supplier": ["supplier__title", "currency"],
          "client": ["client__title", "currency"], "day": ["received_at__date", "currency"],
          "group": ["billing_group__title", "currency"]}


def sms_stats(ctx, by="supplier_client", days=7, date_from=None, date_to=None):
    """SMS stats page: SMS to our numbers grouped, with money in/out, and the clients' answer codes."""
    from core.codes import breakdown
    from sms.models import Message
    from sms.refusals import totals
    start, end, label = _span(ctx, days, date_from, date_to)
    fields = SMS_BY.get(by, SMS_BY["supplier_client"])
    qs = Message.objects.filter(received_at__gte=start, received_at__lt=end)
    rows = list(qs.exclude(status__in=[Message.NO_ROUTE, Message.BLOCKED]).values(*fields)
                .annotate(count=Count("pk"), due_in=Sum("rate_in"), due_out=Sum("rate_out"))
                .annotate(margin=F("due_in") - F("due_out")).order_by("-count")[:MAX])
    for r in rows:
        if "received_at__date" in r:
            r["day"] = str(r.pop("received_at__date"))
    codes = breakdown(qs.values_list("client_code").annotate(n=Count("pk")).values_list("client_code", "n"))
    return _out({"period": label, "page": "/sms/stats/", "by": by, "rows": rows,
                            "client_answer_codes": list(codes)[:20],
                            "sent_back": totals("sms", start, end)})


VOICE_BY = {"supplier_client": ["supplier__title", "client__title", "currency"], "supplier": ["supplier__title", "currency"],
            "client": ["client__title", "currency"], "day": ["start_stamp__date", "currency"],
            "group": ["billing_group__title", "supplier__title", "currency"]}


def voice_stats(ctx, by="supplier_client", days=7, date_from=None, date_to=None):
    """Voice stats page: calls, ASR, ACD, minutes and money, plus hang-up causes."""
    from voice.models import Call
    from voice.views import cause_breakdown
    start, end, label = _span(ctx, days, date_from, date_to)
    fields = VOICE_BY.get(by, VOICE_BY["supplier_client"])
    qs = Call.objects.filter(start_stamp__gte=start, start_stamp__lt=end)
    rows = list(qs.values(*fields).annotate(
        calls=Count("pk"), connected=Count("pk", filter=Q(billsec__gt=0)), secs=Sum("billable_seconds"),
        acd=Avg("billsec", filter=Q(billsec__gt=0)), due_in=Sum("due_in"), due_out=Sum("due_out"),
    ).annotate(margin=F("due_in") - F("due_out")).order_by("-calls")[:MAX])
    for r in rows:
        r["minutes"] = round((r.pop("secs") or 0) / 60, 1)
        r["asr_pct"] = round(r["connected"] / r["calls"] * 100, 1) if r["calls"] else 0
        r["acd_seconds"] = round(r.pop("acd") or 0, 1)
        if "start_stamp__date" in r:
            r["day"] = str(r.pop("start_stamp__date"))
        _money_off(ctx, r)
    causes, sips = cause_breakdown(qs)
    return _out({"period": label, "page": "/voice/stats/", "by": by, "rows": rows,
                            "hangup_causes": list(causes)[:15], "sip_answers": list(sips)[:15]})



def delivery_quality(ctx, days=7):
    """Outbound SMS quality page: per Client delivered %, no-receipt %, receipt delay, top errors."""
    from wholesale.quality import vendor_quality
    try:
        days = max(1, min(int(days), 92))
    except (TypeError, ValueError):
        days = 7
    rows = []
    for r in vendor_quality(days, now=ctx.now):
        rows.append({"client": str(r["vendor"].account), "client_id": r["vendor"].account_id,
                     **{k: r.get(k) for k in ("sent", "delivered", "failed", "waiting", "no_receipt", "unknown",
                                              "delivered_pct", "no_receipt_pct", "median_delay", "p10", "p90",
                                              "flags")},
                     "top_errors": list(r.get("top_errors") or [])[:5]})
    return _out({"period": f"last {days} days", "page": "/wholesale/quality/", "clients": rows,
                            "note": "median_delay, p10, p90 = seconds from sending to the client until their "
                                    "delivery receipt."})


def supplier_traffic(ctx, supplier_id=None, stream="all", channel="all", days=7, date_from=None, date_to=None):
    """Supplier traffic page: what each Supplier sends us, split into streams (Our numbers, Own use, Wholesale
    carried on, Sent back), by country, with money in/out."""
    from sms import traffic
    start, end, label = _span(ctx, days, date_from, date_to)
    stream = stream if stream in traffic.SHOWS else traffic.ALL
    channel = channel if channel in ("all", "sms", "voice") else "all"
    d = traffic.summary(start, end, int(supplier_id) if supplier_id else None, stream, channel)
    rows = sorted(d["rows"], key=lambda r: -r["count"])[:MAX]
    return _out({"period": label, "page": "/suppliers/traffic/", "totals": d["totals"], "rows": rows,
                            "rows_total": len(d["rows"])})


# ---------- accounts ----------

def rate_card(ctx, account_id, side=None, channel="sms"):
    """An account's rate card: the version in use (every country/network rate) and upcoming versions."""
    from crm.models import Account
    from inventory import ratecards as rc
    t = _tools()
    acc = Account.objects.filter(pk=account_id).first()
    if not acc:
        raise t.ToolError("No account with that id. Use find_accounts.")
    channel = channel if channel in ("sms", "voice") else "sms"
    sides = rc.sides(acc)
    if side:
        sides = [s for s in sides if s == side] or sides
    out = {"account": acc.title, "page": f"/accounts/{acc.pk}/rate-card/", "cards": []}
    for s in sides:
        cur = rc.in_use(acc, s, channel=channel)
        card = {"side": "Money in (they pay us)" if s == rc.IN else "Money out (we pay them)", "side_key": s,
                "in_use": None, "upcoming": []}
        if cur:
            rows = rc.export_rows(cur)
            card["in_use"] = {"version": cur.version, "since": t._t(cur.effective_from), "currency": cur.currency,
                              "lines": len(rows), "rates": rows[:150] if ctx.money else
                              [{k: v for k, v in r.items() if "rate" not in k} for r in rows[:150]]}
        for u in rc.upcoming(acc, s, channel=channel):
            card["upcoming"].append({"version": u.version, "from": t._t(u.effective_from)})
        out["cards"].append(card)
    if not ctx.money:
        out["note"] = "No Money section: prices left out."
    return _out(out)


def invoices(ctx, account_id=None, unpaid_only=False, limit=30):
    """Invoices and statements (Money > Documents): number, period, totals, due date, sent and paid."""
    from crm.models import Document
    t = _tools()
    qs = Document.objects.select_related("account").order_by("-period_end", "-pk")
    if account_id:
        qs = qs.filter(account_id=account_id)
    if unpaid_only:
        qs = qs.filter(kind=Document.INVOICE, paid_on__isnull=True)
    today = timezone.localdate()
    rows = [{"number": x.number, "kind": x.get_kind_display(), "account": x.account.title, "account_id": x.account_id,
             "period": f"{x.period_start} to {x.period_end}", "currency": x.currency, "sms": x.sms_count,
             "sms_amount": x.sms_amount, "outbound_sms": x.out_sms_count, "outbound_amount": x.out_sms_amount,
             "calls": x.calls, "minutes": x.minutes, "voice_amount": x.voice_amount, "total_before_vat": x.total,
             "vat": x.vat_amount, "due": str(x.due_date) if x.due_date else None,
             "overdue": bool(x.due_date and x.due_date < today and not x.paid_on and x.kind == Document.INVOICE),
             "sent": t._t(x.sent_at), "send_error": x.last_error or None,
             "paid_on": str(x.paid_on) if x.paid_on else None}
            for x in qs[:max(1, min(int(limit or 30), MAX))]]
    return _out({"page": "/billing/documents/", "documents": rows})


def bill_checks(ctx, limit=10):
    """Money > Check a bill: past comparisons of a bill or old-platform records with ours, and what differed."""
    from reconcile.models import Reconciliation
    t = _tools()
    rows = []
    for r in Reconciliation.objects.select_related("account").order_by("-created_at")[:max(1, min(int(limit or 10), 30))]:
        rep = r.report or {}
        rows.append({"id": r.pk, "page": f"/billing/checks/{r.pk}/", "file": r.filename, "when": t._t(r.created_at),
                     "account": str(r.account) if r.account else None, "traffic": r.get_traffic_display(),
                     "side": r.get_side_display(), "days": f"{r.first_day} to {r.last_day}",
                     "summary": {k: v for k, v in rep.items() if not isinstance(v, (list, dict))}
                     or {k: v for k, v in (rep.get("summary") or {}).items()}})
    return _out({"checks": rows})


# ---------- tools pages ----------

def route_tests(ctx, limit=15):
    """Recent "Send test SMS / Place test call" results: what was tested, the answer code and the receipt."""
    from core.access import can
    from routetests.models import KINDS, RouteTest
    t = _tools()
    kinds = [k for k, v in KINDS.items() if can(ctx.user, v[2])]
    rows = []
    for x in RouteTest.objects.filter(kind__in=kinds).select_related("account").order_by("-created_at")[
            :max(1, min(int(limit or 15), MAX))]:
        rows.append({"id": x.pk, "page": f"/tests/{x.pk}/", "when": t._t(x.created_at), "account": x.account.title,
                     "what": KINDS[x.kind][0], "connection": x.target_label, "to": _hide(ctx, x.destination),
                     "state": x.get_state_display(), "answer": t._code(x.answer_code), "answer_note": x.answer_note,
                     "receipt": x.receipt_stat or None, "receipt_error": x.receipt_err or None,
                     "sip": x.sip_code, "hangup": x.hangup_cause or None, "pdd_ms": x.pdd_ms,
                     "duration": x.duration})
    return _out({"page": "/tests/", "tests": rows})


def captures(ctx, limit=15):
    """Bind captures (PCAPs): which bind, when, the verdict and what it found. Never the file itself."""
    from core.access import can
    from captures.models import KINDS, Capture
    t = _tools()
    kinds = [k for k, v in KINDS.items() if can(ctx.user, v[2])]
    rows = [{"id": c.pk, "page": f"/captures/{c.pk}/", "when": t._t(c.created_at), "account": c.account.title,
             "bind": c.bind_label, "status": c.get_status_display(), "verdict": c.verdict or None,
             "headline": c.headline or None, "facts": c.facts or {}, "error": c.error or None, "packets": c.packets}
            for c in Capture.objects.filter(kind__in=kinds).select_related("account").order_by("-created_at")[
                :max(1, min(int(limit or 15), MAX))]]
    return _out({"page": "/captures/", "captures": rows})


def phone_menus(ctx):
    """Phone menus (IVRs): greeting, keys and where each key goes, and which numbers use each menu."""
    from voice.models import Ivr
    out = []
    for m in Ivr.objects.prefetch_related("options").order_by("title"):
        opts = [{"key": o.key, "label": o.label, "action": o.get_action_display(),
                 "goes_to": str(o.target_client or o.target_menu or o.target_address or
                                (_hide(ctx, o.target_number) if o.target_number else "") or "")}
                for o in m.options.select_related("target_client", "target_menu").order_by("key")]
        out.append({"id": m.pk, "name": m.title, "page": f"/voice/menus/{m.pk}/", "greeting": m.get_greeting_source_display(),
                    "greeting_text": (m.greeting_text or "")[:300], "wait_seconds": m.wait_seconds, "tries": m.tries,
                    "keys": opts, "voicemails_unheard": m.voicemails.filter(heard=False).count()})
    return _out({"page": "/voice/menus/", "menus": out})


def voicemails(ctx, unheard_only=False, limit=20):
    """Voicemails left on our numbers: when, how long, which menu, heard or not. Callers partly hidden."""
    from voice.models import Voicemail
    t = _tools()
    qs = Voicemail.objects.select_related("ivr", "number").order_by("-created_at")
    if unheard_only:
        qs = qs.filter(heard=False)
    rows = [{"id": v.pk, "when": t._t(v.created_at), "seconds": v.seconds, "menu": str(v.ivr) if v.ivr else None,
             "our_number": str(v.number) if v.number else None, "caller": _hide(ctx, v.caller_id),
             "heard": v.heard} for v in qs[:max(1, min(int(limit or 20), MAX))]]
    return _out({"page": "/voice/voicemail/", "voicemails": rows,
                 "unheard": Voicemail.objects.filter(heard=False).count()})


# ---------- owner only ----------

def activity_log(ctx, days=7, area="", query="", limit=40):
    """Activity log (Settings > Activity): who changed what, when, through what (portal, AI, API), before/after."""
    from core.activity_views import _rows
    from core.audit import AREA_NAMES, AREAS
    from core.models import ActivityLog
    from core.tenancy import current_id
    t = _tools()
    try:
        days = max(1, min(int(days), 366))
    except (TypeError, ValueError):
        days = 7
    qs = (ActivityLog.objects.filter(tenant_id=current_id(), at__gte=ctx.now - timedelta(days=days))
          .select_related("user").order_by("-at"))
    if area in AREA_NAMES:
        cond = Q()
        for p in [p for p, a in AREAS if a == area]:
            cond |= Q(action=p) | Q(action__startswith=p + ".")
        qs = qs.filter(cond)
    if query:
        qs = qs.filter(target__icontains=query)
    rows = []
    for r in _rows(qs[:max(1, min(int(limit or 40), 100))]):
        rows.append({"when": t._t(r["e"].at), "who": r["who"], "through": r["via"], "area": r["area"],
                     "what": r["what"], "item": r["e"].target,
                     "changes": [{"field": k, "before": b, "after": a} for k, (b, a) in r["changes"]],
                     "added": dict(r["added"]), "removed": dict(r["removed"]), "extra": dict(r["extra"])})
    return _out({"period": f"last {days} days", "page": "/settings/activity/", "areas": AREA_NAMES,
                     "entries": rows})


def team_and_settings(ctx):
    """The team (logins, roles, sections, edit rights, 2-step sign-in, IP lock), alert settings and the portal's
    AI switches. Never passwords, tokens or keys."""
    from django.contrib.auth import get_user_model
    from core.models import Tenant
    from core.tenancy import current_id
    from monitor.models import AlertSettings
    t = _tools()
    tenant = Tenant.objects.filter(pk=current_id()).first()
    people = []
    for u in get_user_model().objects.filter(profile__tenant=tenant).select_related("profile", "profile__account"):
        p = u.profile
        people.append({"name": u.get_full_name() or u.username, "username": u.username, "email": u.email,
                       "role": p.get_role_display(), "sections": p.sections if p.role == p.ROLE_MEMBER else "all",
                       "can_change": p.can_edit if p.role == p.ROLE_MEMBER else True,
                       "client_account": str(p.account) if p.account_id else None,
                       "two_step_sign_in": bool(p.totp_secret), "ip_locked": bool(p.allowed_ips),
                       "active": u.is_active, "last_sign_in": t._t(u.last_login)})
    a = AlertSettings.for_tenant(tenant) if tenant else AlertSettings()
    alerts = {"on": a.enabled, "email_owners": a.email_owners, "extra_emails": a.extra_emails or None,
              "webhook_set": bool(a.webhook_url), "telegram_bot_set": bool(a.telegram_bot_token),
              "telegram_chat_set": bool(a.telegram_chat_id), "traffic_alerts": a.traffic_alerts,
              "down_after_minutes": a.down_after, "send_recovered": a.send_recovered}
    portal = {}
    if tenant:
        for f in ("assistant_enabled", "ai_routing_changes", "claude_connector", "claude_read_only",
                  "claude_private_data"):
            if hasattr(tenant, f):
                portal[f] = getattr(tenant, f)
        portal["name"] = tenant.name
    return _out({"pages": ["/team/", "/settings/alerts/", "/settings/"], "team": people, "alerts": alerts,
                 "portal": portal})
