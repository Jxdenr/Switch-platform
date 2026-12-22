"""Activity log for portal owners: who changed what, when, and what it was before."""
from core.csvsafe import csv_writer
from urllib.parse import urlencode
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.core.paginator import Paginator
from django.http import HttpResponse
from django.utils import timezone

from .access import owner_required
from .audit import AREA_NAMES, AREAS, area_of, describe
from .models import ActivityLog
from django.shortcuts import render

PERIODS = [("7", "Last 7 days"), ("30", "Last 30 days"), ("90", "Last 90 days"), ("all", "Everything"),
           ("custom", "Custom dates…")]
VIA = {"ui": "Portal", "api": "API", "assistant": "AI help", "connector": "Claude connector", "system": "System",
       "import": "Import"}


EXTRA_WORDS = {"ip": "IP address", "rows": "rows", "problems": "problems", "via": "through"}


def _filtered(request):
    qs = ActivityLog.objects.filter(tenant=request.tenant).select_related("user").order_by("-at")
    f = request.GET
    days = f.get("days") if f.get("days") in dict(PERIODS) else "30"
    day_from = day_to = None
    if days == "custom":
        from .periods import custom_bounds, parse_day
        a, b = parse_day(f.get("from")), parse_day(f.get("to"))
        if a or b:
            start, end, day_from, day_to, _ = custom_bounds(a or b, b or a)
            qs = qs.filter(at__gte=start, at__lt=end)
        else:
            days = "30"
    if days not in ("all", "custom"):
        qs = qs.filter(at__gte=timezone.now() - timedelta(days=int(days)))
    area = f.get("area", "")
    if area in AREA_NAMES:
        prefixes = [p for p, a in AREAS if a == area]
        from django.db.models import Q
        cond = Q()
        for p in prefixes:
            cond |= Q(action=p) | Q(action__startswith=p + ".")
        qs = qs.filter(cond)
    who = f.get("who", "")
    if who.isdigit():
        qs = qs.filter(user_id=int(who))
    q = f.get("q", "").strip()
    if q:
        qs = qs.filter(target__icontains=q)
    return qs, {"days": days, "area": area, "who": who, "q": q, "from": day_from, "to": day_to}


def _rows(entries):
    for e in entries:
        d = e.detail or {}
        changes = d.get("changes") or {}
        extra = [(EXTRA_WORDS.get(k, k.replace("_", " ")), v) for k, v in d.items()
                 if k not in ("changes", "added", "removed") and v not in (None, "")]
        yield {"e": e, "what": describe(e.action), "area": area_of(e.action),
               "who": (e.user.get_full_name() or e.user.username) if e.user else "System",
               "via": VIA.get(e.via, e.via.capitalize()), "changes": sorted(changes.items()),
               "added": sorted((d.get("added") or {}).items()), "removed": sorted((d.get("removed") or {}).items()),
               "extra": extra}


@owner_required
def activity(request):
    qs, f = _filtered(request)
    if request.GET.get("format") == "csv":
        resp = HttpResponse(content_type="text/csv")
        resp["Content-Disposition"] = 'attachment; filename="Activity log.csv"'
        w = csv_writer(resp)
        w.writerow(["When (UTC)", "Who", "Through", "Area", "What", "Item", "Field", "Before", "After"])
        for r in _rows(qs[:20000]):
            base = [r["e"].at.strftime("%Y-%m-%d %H:%M:%S"), r["who"], r["via"], r["area"], r["what"], r["e"].target]
            lines = ([(k, b, a) for k, (b, a) in r["changes"]] + [(k, "", v) for k, v in r["added"]]
                     + [(k, v, "(removed)") for k, v in r["removed"]])
            for k, b, a in lines or [("", "", "")]:
                w.writerow(base + [k, b, a])
        return resp
    page = Paginator(qs, 100).get_page(request.GET.get("page"))
    people = get_user_model().objects.filter(profile__tenant=request.tenant).order_by("username")
    return render(request, "core/activity.html", {
        "nav": "activity", "rows": list(_rows(page.object_list)), "page": page, "f": f, "periods": PERIODS,
        "areas": AREA_NAMES, "people": people,
        "qs": urlencode({k: v for k, v in f.items() if v})})
