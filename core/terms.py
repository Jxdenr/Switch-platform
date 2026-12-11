"""Terms and Conditions every portal login agrees to once, and again whenever VERSION changes.

The text is templates/core/terms_text.html. Change VERSION when the text changes in a way people must
agree to again; the date of the change is a good version."""
from django.conf import settings
from django.contrib.auth.decorators import login_not_required
from django.shortcuts import redirect, render
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_http_methods

from .models import log
from .security import client_ip

VERSION = "2026-12-11"


def needs_terms(user):
    if not (user and user.is_authenticated) or user.is_superuser:
        return False
    p = getattr(user, "profile", None)
    return bool(p and p.tenant_id and p.terms_version != VERSION)


@login_not_required
@require_http_methods(["GET", "POST"])
def terms(request):
    """Shows the Terms. Signed in and not yet agreed: also a tick box to agree."""
    must = needs_terms(request.user)
    nxt = request.POST.get("next") or request.GET.get("next") or "/"
    if not url_has_allowed_host_and_scheme(nxt, {request.get_host()}) or nxt.startswith("/terms/"):
        nxt = "/"
    error = ""
    if request.method == "POST" and must:
        if request.POST.get("agree"):
            p = request.user.profile
            p.terms_version, p.terms_accepted_at, p.terms_ip = VERSION, timezone.now(), client_ip(request)
            p.save(update_fields=["terms_version", "terms_accepted_at", "terms_ip"])
            log(request.user, "terms.accepted", request.user.username, version=VERSION, ip=p.terms_ip)
            return redirect(nxt)
        error = "Tick the box to continue."
    return render(request, "core/terms.html", {"must": must, "next": nxt, "error": error, "version": VERSION,
                                               "company": settings.TERMS_COMPANY})
