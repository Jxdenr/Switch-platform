"""'Send test SMS' / 'Place test call' on one client connection, and the results.

Who can use it: the portal owner, and team members who can *change* the area the connection sits in
(Customers for numbers connections and termination IPs, Outbound SMS for outbound client binds). A test
sends a real message or call, so read-only team members and client logins can't.
"""
import re
import uuid

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render

from core.access import can, is_platform_admin, is_team
from core.models import log
from sms.smpp_server import GSM_SAFE

from . import service
from .models import KINDS, VOICE, RouteTest

MAX_RUNNING = 3  # tests running at once on one connection


def _check(request, section):
    if is_platform_admin(request.user):
        raise PermissionDenied   # platform admins don't see inside portals
    if not can(request.user, section, edit=True):
        raise PermissionDenied


def _digits(v):
    return re.sub(r"[\s()+-]", "", v or "")


def _validate(channel, post):
    """Cleaned values and a dict of field -> problem."""
    errors = {}
    dest = _digits(post.get("destination"))
    if not re.fullmatch(r"\d{6,20}", dest):
        errors["destination"] = "Enter the full number in international format, digits only, e.g. 447700900123."
    src = (post.get("source") or "").strip()
    if channel == VOICE:
        src = _digits(src)
        if not re.fullmatch(r"\d{3,20}", src):
            errors["source"] = "Enter a caller number, digits only, e.g. 447700900123."
    elif not (re.fullmatch(r"\+?\d{3,16}", src) or re.fullmatch(r"[A-Za-z0-9 .&_-]{1,11}", src)):
        errors["source"] = "Up to 11 letters or numbers (e.g. TEST), or a phone number of up to 16 digits."
    text = (post.get("text") or "").strip()
    if channel != VOICE:
        limit = 160 if all(c in GSM_SAFE for c in text) else 70
        if not text:
            errors["text"] = "Enter the message text."
        elif len(text) > limit:
            errors["text"] = (f"Keep it to one SMS: {limit} characters"
                              + (" (it has characters that need Unicode)." if limit == 70 else "."))
    try:
        hold = int(post.get("hold_seconds") or 10)
    except ValueError:
        hold = 10
    if hold not in dict(service.HOLD_CHOICES):
        hold = 10
    return {"destination": dest, "source": src, "text": text if channel != VOICE else "", "hold_seconds": hold}, errors


def new(request, kind, pk):
    if kind not in KINDS:
        raise Http404
    _check(request, KINDS[kind][2])
    target = get_object_or_404(service.target_model(kind), pk=pk)
    channel = KINDS[kind][1]
    why_not = service.testable(kind, target)
    recent = [service.refresh(t) for t in RouteTest.objects.filter(kind=kind, target_id=target.pk)[:10]]
    running = sum(1 for t in recent if t.active)
    values, errors = service.defaults(kind, target), {}
    if request.method == "POST" and not why_not:
        values, errors = _validate(channel, request.POST)
        if running >= MAX_RUNNING:
            errors["form"] = f"{running} tests are still running on this connection. Wait for one to finish."
        if not errors:
            t = service.start(request.user, kind, target, once=request.POST.get("once"), **values)
            if not t.duplicate:
                log(request.user, "route_test.send", t.target_label, to=t.destination, kind=kind)
            else:
                messages.info(request, "That test was already sent a moment ago, so it wasn't sent again.")
            return redirect("route_test_detail", t.pk)
    rate = country = None
    if kind == "vendor-bind" and values.get("destination"):
        rate, country = service.buy_rate(target, values["destination"])
    back = "/tests/" if request.GET.get("from") == "tests" or request.POST.get("from") == "tests" else f"/accounts/{target.account_id}/"
    return render(request, "routetests/new.html", {"back": back,
        "target": target, "kind": kind, "kind_label": KINDS[kind][0], "channel": channel, "acc": target.account,
        "values": values, "errors": errors, "why_not": why_not, "recent": recent, "rate": rate, "country": country,
        "holds": service.HOLD_CHOICES, "ring": service.RING_SECONDS, "bound": getattr(target, "bound", None),
        "nav": "route_tests", "once": uuid.uuid4()})


def detail(request, pk):
    t = get_object_or_404(RouteTest, pk=pk)
    _check(request, t.section)
    t = service.refresh(t)
    return render(request, "routetests/detail.html", {
        "t": t, "acc": t.account, "target": service.target_for(t), "nav": "route_tests"})


def _kinds(request):
    if is_platform_admin(request.user) or not is_team(request.user):
        raise PermissionDenied
    kinds = [k for k, v in KINDS.items() if can(request.user, v[2], edit=True)]
    if not kinds:
        raise PermissionDenied
    return kinds


def test_list(request):
    kinds = _kinds(request)
    rows = [service.refresh(t) for t in
            RouteTest.objects.filter(kind__in=kinds).select_related("account", "requested_by")[:200]]
    conns = service.connections(kinds)
    clients = []
    for c in conns:
        if not clients or clients[-1].pk != c["account"].pk:
            clients.append(c["account"])
    return render(request, "routetests/list.html", {
        "rows": rows, "conns": conns, "clients": clients, "nav": "route_tests",
        "picked": request.GET.get("connection", ""), "pick_error": request.GET.get("error") == "pick"})


def start_pick(request):
    """The "Start a test" picker on /tests/: open the test form for the connection picked."""
    kinds = _kinds(request)
    kind, _, pk = (request.GET.get("connection") or "").partition(":")
    if kind not in kinds or not pk.isdigit():
        return redirect("/tests/?error=pick#start")
    get_object_or_404(service.target_model(kind), pk=int(pk))
    return redirect(f"/tests/new/{kind}/{pk}/?from=tests")
