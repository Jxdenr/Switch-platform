"""The portal's "Claude connector" page: the address to paste into Claude, how to connect, who is
connected, and what was done through it."""
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from core.access import is_owner, is_platform_admin, role
from core.models import ActivityLog, Tenant, log

from .models import Grant
from .oauth import resource_url, who_label


def _portal_user(request):
    if is_platform_admin(request.user):
        return redirect("platform")
    if role(request.user) is None:
        raise PermissionDenied
    return None


def page(request):
    resp = _portal_user(request)
    if resp:
        return resp
    owner = is_owner(request.user)
    grants = Grant.objects.filter(tenant=request.tenant, revoked_at__isnull=True).select_related("user", "client")
    if not owner:
        grants = grants.filter(user=request.user)
    acts = ActivityLog.objects.filter(tenant=request.tenant, via="connector").select_related("user")
    if not owner:
        acts = acts.filter(user=request.user)
    return render(request, "connector/page.html", {
        "nav": "claude", "url": resource_url(request), "owner": owner, "grants": grants[:50],
        "activity": acts[:30], "who": who_label(request.user), "on": request.tenant.claude_connector,
        "read_only": request.tenant.claude_read_only, "private": request.tenant.claude_private_data,
        "routing": request.tenant.ai_routing_changes})


@require_POST
def disconnect(request, pk):
    resp = _portal_user(request)
    if resp:
        return resp
    g = Grant.objects.filter(pk=pk, tenant=request.tenant, revoked_at__isnull=True).first()
    if not g or not (is_owner(request.user) or g.user_id == request.user.pk):
        raise PermissionDenied
    Grant.objects.filter(pk=g.pk).update(revoked_at=timezone.now())
    log(request.user, "connector.disconnect", g.client.name or "Claude", via="ui", login=g.user.email)
    messages.success(request, "Disconnected. That Claude can't reach this portal any more until someone "
                              "connects it again.")
    return redirect("claude_connector")


@require_POST
def switch(request):
    resp = _portal_user(request)
    if resp:
        return resp
    if not is_owner(request.user):
        raise PermissionDenied
    field = request.POST.get("field", "claude_connector")
    if field not in SETTINGS:
        raise PermissionDenied
    on = request.POST.get("on") == "1"
    Tenant.objects.filter(pk=request.tenant.pk).update(**{field: on})
    log(request.user, f"connector.{field}", request.tenant, on=on)
    messages.success(request, SETTINGS[field][on])
    return redirect("claude_connector")


SETTINGS = {
    "claude_connector": {True: "The Claude connector is on for this portal.",
                         False: "The Claude connector is off. Connected Claudes are refused until it's switched on "
                                "again."},
    "claude_read_only": {True: "Claude can now only read in this portal, for every connected login.",
                         False: "Claude can prepare changes again, for logins allowed to make them. Each still "
                                "needs a yes."},
    "ai_routing_changes": {True: "AI can now prepare routing changes, with money in/out shown. Each still needs "
                                 "someone to press Confirm.",
                           False: "AI is back to routing advice only. It can't prepare routing changes."},
    "claude_private_data": {True: "Claude can now see phone numbers and SMS text in this portal.",
                            False: "Phone numbers in records are partly hidden from Claude again, and SMS text "
                                   "isn't shown."},
}
