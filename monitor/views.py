from django import forms
from django.contrib import messages
from django.core.validators import validate_email
from django.db import connection
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.utils import timezone

from core.access import machine_endpoint, owner_required, platform_admin_required
from core.models import log

from . import engine
from .models import AlertEvent, AlertSettings
from .notify import admin_emails, email_ready, owner_emails, send_test, webhook_problem


class AlertSettingsForm(forms.ModelForm):
    class Meta:
        model = AlertSettings
        fields = ["enabled", "email_owners", "extra_emails", "down_after", "send_recovered", "webhook_url"]
        widgets = {"extra_emails": forms.TextInput(attrs={"placeholder": "noc@yourcompany.com, on-call@yourcompany.com"}),
                   "webhook_url": forms.URLInput(attrs={"placeholder": "https://hooks.slack.com/services/..."})}

    def clean_extra_emails(self):
        raw = self.cleaned_data["extra_emails"]
        good = []
        for a in raw.replace(";", ",").split(","):
            a = a.strip()
            if not a:
                continue
            try:
                validate_email(a)
            except forms.ValidationError:
                raise forms.ValidationError(f"“{a}” isn't an email address.")
            good.append(a)
        return ", ".join(good)

    def clean_webhook_url(self):
        url = self.cleaned_data["webhook_url"].strip()
        if url:
            problem = webhook_problem(url)
            if problem:
                raise forms.ValidationError(problem)
        return url


class PlatformAlertForm(AlertSettingsForm):
    class Meta(AlertSettingsForm.Meta):
        fields = ["enabled", "email_owners", "extra_emails", "all_portals", "down_after", "send_recovered",
                  "webhook_url"]
        labels = {"email_owners": "Email the platform admins"}
        help_texts = {"email_owners": "Send alerts to the email address of every platform admin login.",
                      "down_after": "How long one of our own processes must stay stopped before we alert. "
                                    "Each portal's bind alerts use that portal's own setting."}
        widgets = AlertSettingsForm.Meta.widgets


def _page(request, tenant, form_cls, template, ctx):
    cfg = AlertSettings.for_tenant(tenant)
    form = form_cls(request.POST if request.POST.get("action") == "save" else None, instance=cfg)
    if request.method == "POST":
        if request.POST.get("action") == "test":
            e = send_test(tenant)
            log(request.user, "alerts.test", "alerts", tenant=tenant)
            if e.error:
                messages.error(request, f"Test alert not fully sent. {e.error}")
            else:
                messages.success(request, f"Test alert sent to {e.sent_to}.")
            return redirect(request.path)
        if form.is_valid():
            form.save()
            log(request.user, "alerts.settings", "alerts", tenant=tenant)
            messages.success(request, "Saved. Alerts use these settings from the next check (within a minute).")
            return redirect(request.path)
    ctx.update({"form": form, "cfg": cfg,
                "events": AlertEvent.objects.filter(tenant=tenant).select_related("tenant")[:50] if tenant else ctx["events"]})
    return render(request, template, ctx)


@owner_required
def alert_settings(request):
    return _page(request, request.tenant, AlertSettingsForm, "monitor/alert_settings.html",
                 {"nav": "alerts", "owners": owner_emails(request.tenant), "email_ready": email_ready()})


@platform_admin_required
def platform_alerts(request):
    return _page(request, None, PlatformAlertForm, "monitor/platform_alerts.html", {
        "nav": "platform_alerts", "admins": admin_emails(), "email_ready": email_ready(),
        "components": engine.components(),
        "events": AlertEvent.objects.select_related("tenant")[:100]})


@machine_endpoint
def health_status(request):
    """For an outside uptime checker (UptimeRobot, Better Stack...). 200 when everything is running,
    503 when something isn't. Names our processes only: nothing about any portal."""
    checks = {}
    try:
        with connection.cursor() as c:
            c.execute("SELECT 1")
        checks["database"] = "ok"
    except Exception:
        checks["database"] = "down"
    if checks["database"] == "ok":
        for name, _, up, at in engine.components():
            checks[name] = "ok" if up else "stopped"
    ok = all(v == "ok" for v in checks.values())
    return JsonResponse({"status": "ok" if ok else "problem", "checks": checks,
                         "time": timezone.now().isoformat(timespec="seconds")}, status=200 if ok else 503)
