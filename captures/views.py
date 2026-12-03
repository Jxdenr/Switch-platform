"""'Capture this bind': record a bind's SMPP traffic, explain it, and offer the PCAP file.

Who can use it: the portal owner, and team members who can *change* the area the bind sits in
(Customers for SMPP users and SMSCs, Wholesale for vendor binds). Read-only team members and
client logins can't, because a capture can contain passwords and message text.
"""
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from core.access import can, is_platform_admin, is_team
from core.models import log

from . import service
from .explain import connection_rows, explain
from .models import KINDS, Capture


def _check(request, section):
    if is_platform_admin(request.user):
        raise PermissionDenied   # platform admins don't see inside portals
    if not can(request.user, section, edit=True):
        raise PermissionDenied


def _sections(user):
    return [s for s in {v[2] for v in KINDS.values()} if can(user, s, edit=True)]


def _capture(request, pk):
    c = get_object_or_404(Capture, pk=pk)
    _check(request, c.section)
    return c


def new(request, kind, pk):
    if kind not in KINDS:
        raise Http404
    _check(request, KINDS[kind][2])
    bind = get_object_or_404(service.bind_model(kind), pk=pk)
    recent = Capture.objects.filter(kind=kind, bind_id=bind.pk)[:10]
    running = next((c for c in recent if service.refresh(c).active), None)
    if request.method == "POST":
        if running:
            messages.error(request, "A capture of this bind is already running.")
            return redirect("capture_detail", running.pk)
        try:
            seconds = int(request.POST.get("seconds", 120))
        except ValueError:
            seconds = 120
        if seconds not in dict(service.DURATIONS):
            seconds = 120
        c = service.start(request.user, kind, bind, seconds,
                          hide_passwords=request.POST.get("hide_passwords") == "on",
                          hide_text=request.POST.get("hide_text") == "on")
        log(request.user, "capture.start", c.bind_label, seconds=seconds,
            hide_passwords=c.hide_passwords, hide_text=c.hide_text)
        return redirect("capture_detail", c.pk)
    return render(request, "captures/new.html", {
        "bind": bind, "kind": kind, "kind_label": KINDS[kind][0], "side": KINDS[kind][1], "acc": bind.account,
        "durations": service.DURATIONS, "recent": recent, "running": running, "keep_hours": _keep_hours(),
        "nav": "binds"})


def detail(request, pk):
    c = service.refresh(_capture(request, pk))
    bind = service.bind_for(c)
    result = None
    if c.status in (Capture.DONE, Capture.DELETED) and c.facts:
        result = explain(c, bind, c.facts) if bind else None
    return render(request, "captures/detail.html", {
        "c": c, "bind": bind, "acc": c.account, "result": result, "rows": connection_rows(c.facts or {}),
        "agent_missing": service.agent_missing(c), "keep_hours": _keep_hours(), "nav": "binds"})


def download(request, pk):
    c = service.refresh(_capture(request, pk))
    path = service.file_path(c)
    if not c.has_file or not path.exists():
        messages.error(request, "This capture's file has expired or was deleted.")
        return redirect("capture_detail", c.pk)
    from django.utils import timezone
    Capture.objects.filter(pk=c.pk).update(downloads=c.downloads + 1, last_download_at=timezone.now(),
                                           last_download_by=request.user)
    log(request.user, "capture.download", c.bind_label)
    name = f"{c.bind_label.split(' (')[0]} {c.created_at:%Y%m%d-%H%M}.pcap".replace("/", "-").replace('"', "")
    return FileResponse(open(path, "rb"), as_attachment=True, filename=name,
                        content_type="application/vnd.tcpdump.pcap")


@require_POST
def delete(request, pk):
    c = _capture(request, pk)
    service.delete_file(c)
    log(request.user, "capture.delete", c.bind_label)
    messages.success(request, "Capture file deleted.")
    return redirect("capture_detail", c.pk)


def capture_list(request):
    if is_platform_admin(request.user) or not is_team(request.user):
        raise PermissionDenied
    sections = _sections(request.user)
    if not sections:
        raise PermissionDenied
    kinds = [k for k, v in KINDS.items() if v[2] in sections]
    rows = [service.refresh(c) for c in Capture.objects.filter(kind__in=kinds).select_related("account", "requested_by")[:100]]
    return render(request, "captures/list.html", {"rows": rows, "keep_hours": _keep_hours(), "nav": "binds"})


def _keep_hours():
    from django.conf import settings
    return settings.CAPTURE_KEEP_HOURS
