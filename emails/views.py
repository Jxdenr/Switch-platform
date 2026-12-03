"""Master admin's Email page: is sending set up, send a test, and every recent email with its result."""
from datetime import timedelta

from django import forms
from django.contrib import messages
from django.shortcuts import redirect, render
from django.utils import timezone

from core.access import platform_admin_required
from core.models import log
from core.tenancy import all_tenants

from . import sender
from .models import EmailLog


class TestEmailForm(forms.Form):
    to = forms.EmailField(label="Send a test to", max_length=254,
                          help_text="Any inbox you can check. If it arrives (look in spam too), email is working.")


def waiting_documents():
    """Invoices and statements created but not sent yet because of an error, across every portal."""
    from crm.models import Document
    with all_tenants():
        return Document.objects.filter(sent_at__isnull=True).exclude(last_error="").count()


@platform_admin_required
def email_page(request):
    form = TestEmailForm(request.POST or None, initial={"to": request.user.email})
    if request.method == "POST" and form.is_valid():
        to = form.cleaned_data["to"]
        st = sender.status()
        body = (f"This is a test email from your switch platform.\n\nIf you can read this, sending works.\n\n"
                f"Provider: {st['provider_name']}\nSent from: {st['from']}\nTime: {timezone.now():%d %b %Y %H:%M} UTC\n")
        result = sender.send(EmailLog.TEST, "Test email from your switch platform", [to], body)
        log(request.user, "email.test", to, ok=result.ok)
        if result.ok:
            messages.success(request, f"Test email sent to {to}. If it isn't in the inbox in a minute, check spam.")
        else:
            messages.error(request, f"Not sent: {result.error}")
        return redirect("platform_email")
    day = timezone.now() - timedelta(hours=24)
    recent = EmailLog.objects.select_related("tenant")[:50]
    return render(request, "emails/email.html", {
        "nav": "platform_email", "form": form, "st": sender.status(), "recent": recent,
        "n_sent": EmailLog.objects.filter(at__gte=day, status=EmailLog.SENT).count(),
        "n_failed": EmailLog.objects.filter(at__gte=day, status=EmailLog.FAILED).count(),
        "n_waiting": waiting_documents()})
