"""Master admin pages: the whole switch in one place, for the platform admin only.

Overview (problems, server, services, every portal), All binds, Errors and the Runbook.
These read across portals (core.monitor, core.platform_stats): bind state, counts, error text, and
traffic counts and money per portal. Never SMS contents or phone numbers.
"""
from django.core.paginator import Paginator
from django.shortcuts import get_object_or_404, render
from django.utils import timezone

from . import monitor, platform_stats
from .dashboard import PERIODS
from .access import platform_admin_required
from .models import SystemEvent, Tenant
from .runbook import SECTIONS, SERVER

STATES = [("", "Every state"), ("down", "Down only"), ("up", "Up only"), ("disabled", "Turned off only")]


@platform_admin_required
def overview(request):
    now = timezone.now()
    portals = monitor.portal_rows(now)
    services = monitor.service_rows(now)
    server = monitor.server_checks()
    problems = monitor.problems(now)
    day = now - timezone.timedelta(hours=24)
    period = request.GET.get("period") if request.GET.get("period") in dict(PERIODS) else "7d"
    traffic = platform_stats.portal_traffic(period)
    traffic["rows"], sort = platform_stats.sort_rows(traffic["rows"], request.GET.get("sort", "-revenue"))
    return render(request, "core/platform_overview.html", {
        "nav": "platform", "problems": problems, "portals": portals, "services": services, "server": server,
        "n_down": sum(p["down"] for p in portals), "n_up": sum(p["up"] for p in portals),
        "n_failed": sum(p["failed"] for p in portals),
        "n_errors": SystemEvent.objects.filter(at__gte=day, level="error").count(),
        "services_ok": sum(s["status"] == monitor.OK for s in services),
        "recent": SystemEvent.objects.select_related("tenant")[:5], "now": now,
        "traffic": traffic, "period": period, "periods": PERIODS, "period_label": dict(PERIODS)[period],
        "sort": sort, "sorts": _sort_links(sort, period)})


def _sort_links(sort, period):
    """{column: {"url", "arrow"}}: click a header to sort by it, click again to flip the order."""
    out = {}
    for col in platform_stats.SORTS:
        on = sort.lstrip("-") == col
        desc = sort.startswith("-")
        nxt = (col if desc else "-" + col) if on else ("-" + col if col != "name" else col)
        out[col] = {"url": f"?period={period}&sort={nxt}#traffic", "arrow": ("↓" if desc else "↑") if on else ""}
    return out


@platform_admin_required
def portal_activity(request, pk):
    """One portal on one page: traffic, money, binds, errors, alerts and billing. Counts and money only."""
    from monitor.models import AlertEvent
    t = get_object_or_404(Tenant, pk=pk)
    period = request.GET.get("period") if request.GET.get("period") in dict(PERIODS) else "7d"
    d = platform_stats.portal_detail(t, period)
    binds = monitor.all_binds(t.pk)
    for b in binds:
        b["kind_label"] = dict(monitor.KINDS)[b["kind"]]
    health = next((r for r in monitor.portal_rows() if r["t"].pk == t.pk), None)
    return render(request, "core/platform_activity.html", {
        "nav": "platform", "t": t, "d": d, "period": period, "periods": PERIODS,
        "period_label": dict(PERIODS)[period], "health": health, "binds": binds,
        "n_down": sum(b["state"] == "down" for b in binds),
        "errors": SystemEvent.objects.filter(tenant=t)[:8],
        "alerts": AlertEvent.objects.filter(tenant=t)[:8],
        "billing": platform_stats.billing(t)})


@platform_admin_required
def binds(request):
    portals = list(Tenant.objects.order_by("name"))
    names = {t.pk: t.name for t in portals}
    portal = request.GET.get("portal", "")
    portal_id = int(portal) if portal.isdigit() and int(portal) in names else None
    state = request.GET.get("state", "") if request.GET.get("state") in dict(STATES) else ""
    kind = request.GET.get("kind", "") if request.GET.get("kind") in dict(monitor.KINDS) else ""
    rows = monitor.all_binds(portal_id)
    every = len(rows)
    if state:
        rows = [r for r in rows if r["state"] == state]
    if kind:
        rows = [r for r in rows if r["kind"] == kind]
    for r in rows:
        r["portal"] = names.get(r["tenant_id"], "")
        r["kind_label"] = dict(monitor.KINDS)[r["kind"]]
    return render(request, "core/platform_binds.html", {
        "nav": "platform_binds", "rows": rows, "every": every, "portals": portals, "portal": portal_id,
        "state": state, "states": STATES, "kind": kind, "kinds": monitor.KINDS,
        "n_down": sum(r["state"] == "down" for r in monitor.all_binds(portal_id))})


@platform_admin_required
def errors(request):
    portals = list(Tenant.objects.order_by("name"))
    names = {t.pk: t.name for t in portals}
    qs = SystemEvent.objects.select_related("tenant")
    portal = request.GET.get("portal", "")
    if portal.isdigit():
        qs = qs.filter(tenant_id=int(portal))
    source = request.GET.get("source", "")
    sources = sorted(set(SystemEvent.objects.values_list("source", flat=True)))
    if source in sources:
        qs = qs.filter(source=source)
    page = Paginator(qs, 50).get_page(request.GET.get("page"))
    deliveries = monitor.failed_deliveries()
    for d in deliveries:
        d["portal"] = names.get(d["tenant_id"], "")
    return render(request, "core/platform_errors.html", {
        "nav": "platform_errors", "page": page, "portals": portals, "portal": int(portal) if portal.isdigit() else None,
        "sources": sources, "source": source, "deliveries": deliveries, "documents": monitor.failed_documents(),
        "names": names})


@platform_admin_required
def runbook(request):
    return render(request, "core/platform_runbook.html", {"nav": "platform_runbook", "sections": SECTIONS,
                                                          "server": SERVER})
