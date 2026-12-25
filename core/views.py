from django.contrib.auth.decorators import login_required
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from core.access import machine_endpoint, client_account, portal_view, require
from core.params import safe_back
from crm.models import SmppUser, Smsc
from inventory.models import Allocation, Number
from sms.models import Message
from voice.models import Call


@portal_view()
def dashboard(request):
    from . import dashboard as d
    acc = client_account(request.user)
    if acc and not acc.is_client and hasattr(acc, "wholesale_customer"):
        return redirect("my_setup")  # only sends SMS out: nothing inbound to show here
    per = d.get_period(request.GET)
    start, end, (pstart, pend) = per.start, per.end, per.prev
    if acc:  # a client's choice comes from its own numbers and calls only, never another client's traffic
        live_alloc = Allocation.objects.filter(client=acc, ends_at__isnull=True)
        has_voice = live_alloc.filter(channel="voice").exists() or Call.objects.filter(client=acc).exists()
        has_sms = live_alloc.filter(channel="sms").exists() or Message.objects.filter(client=acc).exists()
    else:
        has_voice = Call.objects.exists()
        has_sms = Message.objects.exists()
    channel = d.pick_channel(request.GET.get("channel"), has_sms, has_voice)
    # Money in different currencies is never added up: headline the biggest one, list the others.
    cur_rows = d.currencies(start, end, channel, acc)
    cur = cur_rows[0][0] if cur_rows else d.main_currency(pstart, pend, channel, acc)
    now_t, prev_t = d.totals(start, end, channel, acc, cur), d.totals(pstart, pend, channel, acc, cur)
    sms_all, sms_prev = d.totals(start, end, channel, acc), d.totals(pstart, pend, channel, acc)
    now_t.update(sms=sms_all["sms"], minutes=sms_all["minutes"], calls=sms_all["calls"])
    from .models import Currency
    sym = {c.code: c.symbol for c in Currency.objects.all()}
    ctx = {"nav": "dashboard", "is_client": bool(acc), "per": per, "channel": channel,
           "channels": d.CHANNELS, "period_label": per.label,
           "cur": cur, "sym": sym.get(cur, ""),
           "other_currencies": [(c, sym.get(c, ""), i, o) for c, i, o in cur_rows[1:]],
           "t": now_t, "delta": {"due_in": d.change(now_t["due_in"], prev_t["due_in"]),
                                 "due_out": d.change(now_t["due_out"], prev_t["due_out"]),
                                 "sms": d.change(sms_all["sms"], sms_prev["sms"]),
                                 "minutes": d.change(sms_all["minutes"], sms_prev["minutes"])},
           "dl": d.delivery(start, end, channel, acc),
           "chart": d.chart(d.series(start, end, channel, per.hourly, acc, cur)),
           "has_voice": has_voice}
    if acc:
        from crm.models import HttpEndpoint
        live = Allocation.objects.filter(client=acc, ends_at__isnull=True)
        ctx.update({
            "my_numbers": live.values("number").distinct().count(),
            "my_sms_numbers": live.filter(channel="sms").count(), "my_voice_numbers": live.filter(channel="voice").count(),
            "my_failed": Message.objects.filter(client=acc, status=Message.FAILED, received_at__gte=start,
                                                received_at__lt=end).count(),
            "my_endpoints": HttpEndpoint.objects.filter(account=acc),
            "my_binds": SmppUser.objects.filter(account=acc, role="client")})
    else:
        failed = Message.objects.filter(status=Message.FAILED, received_at__gte=start, received_at__lt=end)
        n_numbers = Number.objects.count()
        n_alloc = Allocation.objects.filter(ends_at__isnull=True).values("number").distinct().count()
        ctx.update({
            "unrouted": d.unrouted(start, end, channel),
            "top_suppliers": d.top_accounts(start, end, channel, "supplier", cur),
            "top_clients": d.top_accounts(start, end, channel, "client", cur),
            "split": {"supplier": d.volume_split(start, end, channel, "supplier"),
                      "client": d.volume_split(start, end, channel, "client")},
            "down": (list(SmppUser.objects.filter(enabled=True, bound=False).select_related("account"))
                     + list(Smsc.objects.filter(enabled=True, bound=False).select_related("account"))),
            "n_failed": failed.count(), "recent_failed": failed.select_related("client")[:5],
            "n_numbers": n_numbers, "n_alloc": n_alloc,
            "alloc_pct": (n_alloc / n_numbers * 100) if n_numbers else 0})
    if not acc:
        from core.access import can, is_owner
        from .models import SECTION_KEYS
        from . import attention
        ctx["attention"] = attention.items(request.user, {k: can(request.user, k) for k in SECTION_KEYS})
        ctx["attn_owner"] = is_owner(request.user)
    return render(request, "core/dashboard.html", ctx)


@login_required
@require_POST
def set_ui(request):
    p = request.user.profile
    if request.POST.get("colourway") in ("harbour", "graphite", "paper", "midnight", "mist"):
        p.colourway = request.POST["colourway"]
    if request.POST.get("layout") in ("sidebar", "top", "rail"):
        p.layout = request.POST["layout"]
    p.save()
    resp = redirect(safe_back(request, "dashboard"))
    resp.delete_cookie("cw")
    resp.delete_cookie("layout")
    return resp


@machine_endpoint
def health(request):
    return HttpResponse("ok")


def help_js(request):
    """The explanations behind every (i) tip and hover text. Cached by the browser; the URL changes when they do."""
    from core import help as h
    body, _ = h.ui_payload()
    resp = HttpResponse(body, content_type="application/javascript; charset=utf-8")
    resp["Cache-Control"] = "private, max-age=31536000, immutable" if request.GET.get("v") else "private, no-cache"
    return resp


@portal_view()
def status_codes(request):
    """Every telecom status code the switch shows, with what it means. ?q= searches all of them."""
    from core import codes
    q = request.GET.get("q", "").strip()
    fam = request.GET.get("family", "")
    families = []
    for key, title, about in codes.FAMILIES:
        if fam and fam != key:
            continue
        rows = codes.catalogue(key)
        if q:
            ql = q.lower()
            rows = [c for c in rows if ql in f"{c.key} {c.label} {c.name} {c.meaning}".lower()]
        if rows or not q:
            families.append({"key": key, "title": title, "about": about, "rows": rows})
    return render(request, "core/codes.html", {
        "nav": "codes", "families": families, "q": q, "family": fam, "all_families": codes.FAMILIES,
        "kinds": [(codes.TONE[k], w) for k, w in codes.KIND_WORDS.items()]})


@portal_view()
def search(request):
    """Find anything: numbers, billing groups, suppliers and clients in this portal.
    ?format=json feeds the drop-down under the top search box."""
    from django.http import JsonResponse

    from . import search as s
    q = request.GET.get("q", "").strip()[:80]
    if request.GET.get("format") == "json":
        return JsonResponse({"q": q, "groups": s.find(request.user, q)})
    groups = s.find(request.user, q, limit=s.PAGE_LIMIT)
    return render(request, "core/search.html", {"q": q, "groups": groups, "nav": "search",
                                                "total": sum(g["total"] for g in groups)})
