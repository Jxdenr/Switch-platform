from django import forms
from django.contrib import messages
from django.core.validators import validate_email
from django.db import connection
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.utils import timezone

from core.access import machine_endpoint, owner_required, platform_admin_required, require
from core.models import log

from . import engine
from .models import AlertEvent, AlertSettings, IntentionalLoss
from .notify import admin_emails, email_ready, owner_emails, send_test, webhook_problem


class AlertSettingsForm(forms.ModelForm):
    class Meta:
        model = AlertSettings
        fields = ["enabled", "email_owners", "extra_emails", "down_after", "send_recovered", "traffic_alerts",
                  "telegram_bot_token", "telegram_chat_id", "webhook_url"]
        widgets = {"extra_emails": forms.TextInput(attrs={"placeholder": "noc@yourcompany.com, on-call@yourcompany.com"}),
                   "webhook_url": forms.URLInput(attrs={"placeholder": "https://hooks.slack.com/services/..."}),
                   "telegram_bot_token": forms.PasswordInput(render_value=False, attrs={"autocomplete": "off"}),
                   "telegram_chat_id": forms.TextInput(attrs={"placeholder": "-1001234567890 or @yournoc"})}

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        if self.instance.telegram_bot_token:
            self.fields["telegram_bot_token"].widget.attrs["placeholder"] = "Saved (type a new one to change it)"

    def clean_telegram_bot_token(self):
        import re
        token = (self.cleaned_data.get("telegram_bot_token") or "").strip()
        if not token:
            return self.instance.telegram_bot_token  # blank keeps the saved one (it's never shown)
        if token.lower() == "remove":
            return ""
        if not re.fullmatch(r"\d{5,15}:[A-Za-z0-9_-]{30,60}", token):
            raise forms.ValidationError("That doesn't look like a bot token. It's two parts with a colon, like "
                                        "123456789:AAE... Type remove to delete the saved one.")
        return token

    def clean_telegram_chat_id(self):
        import re
        chat = (self.cleaned_data.get("telegram_chat_id") or "").strip()
        if chat and not re.fullmatch(r"-?\d{3,20}|@[A-Za-z][A-Za-z0-9_]{3,40}", chat):
            raise forms.ValidationError("Use the chat's number (groups start with -100...) or a channel's @name.")
        return chat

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


class AttentionForm(forms.ModelForm):
    """What the dashboard's Needs attention box flags as a traffic drop."""
    class Meta:
        model = AlertSettings
        fields = ["drop_percent", "drop_min_sms", "drop_min_minutes"]


class PlatformAlertForm(AlertSettingsForm):
    class Meta(AlertSettingsForm.Meta):
        fields = ["enabled", "email_owners", "extra_emails", "all_portals", "down_after", "send_recovered",
                  "telegram_bot_token", "telegram_chat_id", "webhook_url"]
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
    cfg = AlertSettings.for_tenant(request.tenant)
    is_att = request.POST.get("action") == "attention"
    att = AttentionForm(request.POST if is_att else None, instance=cfg, prefix="att")
    if is_att and att.is_valid():
        att.save()
        log(request.user, "alerts.settings", "alerts", tenant=request.tenant)
        messages.success(request, "Saved. The dashboard uses these from now on.")
        return redirect(request.path)
    return _page(request, request.tenant, AlertSettingsForm, "monitor/alert_settings.html",
                 {"nav": "alerts", "owners": owner_emails(request.tenant), "email_ready": email_ready(),
                  "att_form": att, "intentional": IntentionalLoss.objects.select_related("supplier", "client", "country")})


def _back(request):
    nxt = request.POST.get("next", "")
    return redirect(nxt if nxt.startswith("/") and not nxt.startswith("//") else "dashboard")


@require("money")
def loss_intentional(request):
    """'Loss is intentional' on a Needs attention item: stop flagging this route. POST only."""
    from crm.models import Account
    from core.models import Country
    if request.method != "POST":
        return redirect("dashboard")
    p = request.POST
    ch = p.get("channel")
    sup = Account.objects.filter(pk=p.get("supplier") or 0).first()
    cli = Account.objects.filter(pk=p.get("client") or 0).first()
    ctry = Country.objects.filter(pk=p.get("country")).first() if (p.get("country") or "").isdigit() else None
    if ch not in dict(IntentionalLoss.CHANNELS) or not sup or not cli:
        messages.error(request, "Couldn't find that route. Nothing was changed.")
        return _back(request)
    IntentionalLoss.objects.get_or_create(channel=ch, supplier=sup, client=cli, country=ctry,
                                          defaults={"marked_by": request.user})
    log(request.user, "alerts.settings", "alerts", tenant=request.tenant)
    messages.success(request, f"Marked {sup} to {cli} as an intentional loss. It won't be flagged again. "
                              "You can undo this under Settings, Alerts.")
    return _back(request)


@require("money")
def loss_flag_again(request, pk):
    if request.method == "POST":
        IntentionalLoss.objects.filter(pk=pk).delete()
        messages.success(request, "That route will be flagged again if it loses money.")
    return _back(request)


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


@machine_endpoint
def health_deploy(request):
    """Deployment gate. Queue backlogs are warnings because a carrier may be offline."""
    from django.db.migrations.executor import MigrationExecutor

    checks, warnings = {}, []
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
        checks["database"] = "ok"
        executor = MigrationExecutor(connection)
        pending = executor.migration_plan(executor.loader.graph.leaf_nodes())
        checks["migrations"] = "pending" if pending else "ok"
        components = {name: up for name, _, up, _ in engine.components()}
        required = ("worker", "smpp", "router", "bindstatus", "alerts", "assistant", "statements")
        for name in required:
            checks[name] = "ok" if components.get(name, False) else "stopped"
    except Exception:
        checks["dependency"] = "unavailable"
    if all(value == "ok" for value in checks.values()):
        try:
            warnings = [name for name, _, up, _ in engine.queues(timezone.now()) if not up]
        except Exception:
            warnings = ["Queue checks unavailable"]
    ok = all(value == "ok" for value in checks.values())
    return JsonResponse({"status": "ok" if ok else "problem", "checks": checks, "warnings": warnings},
                        status=200 if ok else 503)
