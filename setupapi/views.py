"""Portal pages for the setup API: the owner's keys page and the docs (for any team login)."""
from django import forms
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from core.access import owner_required, require
from core.iplock import tidy, validate_ip_list
from core.models import Profile, log
from imports import kinds as K

from . import api, spec
from .models import SetupKey


class KeyForm(forms.Form):
    name = forms.CharField(max_length=80, label="Name",
                           help_text="What will use this key, so you know which to revoke later, e.g. \"Billing "
                                     "system\" or \"NOC scripts\".")
    works_as = forms.ModelChoiceField(queryset=None, label="Works as",
                                  help_text="The key gets exactly this login's areas and edit rights. Bulk setup "
                                            "(creating companies, binds, numbers, rates) needs the portal owner.")
    can_change = forms.TypedChoiceField(
        label="Access", coerce=lambda v: v == "1", initial="1",
        choices=[("1", "Read and make changes"), ("0", "Read only")],
        help_text="Read only keys can look things up but never change anything.")
    allowed_ips = forms.CharField(
        max_length=500, required=False, label="Allowed IP addresses",
        help_text="Optional. The key only works from these addresses or ranges, comma separated "
                  "(e.g. 203.0.113.10, 198.51.100.0/24). Blank = any address.")

    def __init__(self, *a, tenant=None, **kw):
        super().__init__(*a, **kw)
        users = get_user_model().objects.filter(
            is_active=True, profile__tenant=tenant,
            profile__role__in=[Profile.ROLE_OWNER, Profile.ROLE_MEMBER]).order_by("profile__role", "username")
        self.fields["works_as"].queryset = users
        self.fields["works_as"].label_from_instance = lambda u: (
            f"{u.get_full_name() or u.username} ({'owner' if u.profile.role == Profile.ROLE_OWNER else 'team member'})")
        self.fields["works_as"].empty_label = "Choose a login"

    def clean_allowed_ips(self):
        v = tidy(self.cleaned_data.get("allowed_ips", ""))
        try:
            validate_ip_list(v)
        except ValidationError as e:
            raise forms.ValidationError(e.messages)
        return v


@owner_required
def keys(request):
    form = KeyForm(request.POST or None, tenant=request.tenant,
                   initial={"works_as": request.user.pk})
    new_key = None
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        key, new_key = SetupKey.issue(tenant=request.tenant, user=d["works_as"], name=d["name"],
                                      can_change=d["can_change"], allowed_ips=d["allowed_ips"],
                                      created_by=request.user)
        log(request.user, "setupapi.key.add", key, works_as=d["works_as"].username,
            access="change" if d["can_change"] else "read", ips=d["allowed_ips"] or "any")
        form = KeyForm(tenant=request.tenant, initial={"works_as": request.user.pk})
    rows = SetupKey.objects.filter(tenant=request.tenant, revoked_at__isnull=True).select_related("user")
    return render(request, "setupapi/keys.html", {"nav": "setup_api", "form": form, "keys": rows,
                                                  "new_key": new_key})


@owner_required
@require_POST
def revoke(request, pk):
    key = get_object_or_404(SetupKey, pk=pk, tenant=request.tenant, revoked_at__isnull=True)
    SetupKey.objects.filter(pk=key.pk).update(revoked_at=timezone.now())
    log(request.user, "setupapi.key.revoke", key)
    messages.success(request, f"Revoked {key.name}. Anything still using it is refused from now on.")
    return redirect("setup_api_keys")


@require()
def docs(request):
    kinds = [{"key": k.key, "path": f"/api/v1/{spec.SLUG_OF[k.key]}/", "sheet": k.sheet, "label": k.label,
              "cols": k.cols} for k in K.KINDS]
    base = request.build_absolute_uri("/").rstrip("/")
    return render(request, "setupapi/docs.html", {
        "nav": "setup_api_docs", "endpoints": spec.endpoints(), "kinds": kinds, "change_kinds": spec.CHANGE_KINDS,
        "errors": spec.ERRORS, "base": base, "rate": api.RATE, "max_limit": api.MAX_LIMIT})


@require()
def openapi_download(request):
    return JsonResponse(spec.openapi(request.build_absolute_uri("/").rstrip("/")))


@api.endpoint()
def openapi_json(request, ctx):
    return JsonResponse(spec.openapi(request.build_absolute_uri("/").rstrip("/")))
