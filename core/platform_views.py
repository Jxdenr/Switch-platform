"""Master admin pages: the whole switch in one place, for the platform admin only.

Overview (problems, server, services, every portal), All binds, Errors and the Runbook.
These read across portals (core.monitor, core.platform_stats): bind state, counts, error text, and
traffic counts and money per portal. Never SMS contents or phone numbers.
"""
from django import forms
from django.contrib import messages
from django.core.paginator import Paginator
from django.db.models import Count
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from . import monitor, platform_stats
from .dashboard import PERIODS
from .access import platform_admin_required
from .models import Country, Currency, PaymentTerms, SystemEvent, Tenant, log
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


# --- Shared lists: the reference data every portal uses ------------------------------------------

class CurrencyForm(forms.ModelForm):
    class Meta:
        model = Currency
        fields = ["code", "name", "symbol"]
        help_texts = {"code": "The 3-letter ISO code, e.g. KES.", "name": "Shown in dropdowns, e.g. Kenyan Shilling.",
                      "symbol": "Optional. Shown before amounts, e.g. KSh. Blank = just the code."}

    def clean_code(self):
        return self.cleaned_data["code"].strip().upper()


class TermsForm(forms.ModelForm):
    class Meta:
        model = PaymentTerms
        fields = ["title", "cycle", "interval_2"]


class NetworkImportForm(forms.Form):
    csv = forms.FileField(label="Network file (CSV)",
                          help_text="Columns: country, network, MCC, MNC, prefixes. Several prefixes in one row "
                                    "can be separated by spaces. A prefix already listed moves to the network in "
                                    "the file.")


@platform_admin_required
def lists(request):
    """Countries, currencies, payment terms and mobile networks are shared by every portal, so only
    the platform admin changes them (a portal changing them would change every other portal too)."""
    from wholesale.models import Network
    from wholesale.views import import_networks
    edit = PaymentTerms.objects.filter(pk=request.GET.get("terms")).first()
    cur_form, terms_form, net_form = CurrencyForm(), TermsForm(instance=edit), NetworkImportForm()
    if request.method == "POST":
        what = request.POST.get("what")
        if what == "currency":
            cur_form = CurrencyForm(request.POST)
            if cur_form.is_valid():
                c = cur_form.save()
                log(request.user, "platform.currency.add", target=c.code)
                messages.success(request, f"Added {c.code}. Every portal can use it now.")
                return redirect("/platform/lists/#currencies")
        elif what == "terms":
            terms_form = TermsForm(request.POST, instance=edit)
            if terms_form.is_valid():
                t = terms_form.save(commit=False)
                t.interval_1 = 7 if t.cycle == PaymentTerms.WEEKLY else 30
                t.save()
                log(request.user, "platform.terms.save", target=t.title)
                messages.success(request, f"Saved payment terms {t.title}.")
                return redirect("/platform/lists/#terms")
        elif what == "networks":
            net_form = NetworkImportForm(request.POST, request.FILES)
            if net_form.is_valid():
                added, errors = import_networks(net_form.cleaned_data["csv"].read().decode("utf-8-sig", "replace"))
                log(request.user, "platform.networks.import", detail=f"{added} prefixes")
                messages.success(request, f"Imported {added} prefixes.")
                for e in errors[:10]:
                    messages.error(request, e)
                return redirect("/platform/lists/#networks")
    nets = Network.objects.select_related("country").annotate(n_prefixes=Count("prefixes"))
    return render(request, "core/platform_lists.html", {
        "nav": "platform_lists", "currencies": Currency.objects.all(), "terms": PaymentTerms.objects.all(),
        "networks": nets, "n_countries": Country.objects.count(), "cur_form": cur_form, "terms_form": terms_form,
        "net_form": net_form, "editing": edit})
