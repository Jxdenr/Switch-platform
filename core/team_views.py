"""Logins: a portal owner manages the portal's team and client logins; the platform admin
creates, brands and suspends portals and invites each portal's owner."""
from django import forms
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Count, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from . import monitor, tenancy
from .access import owner_required, platform_admin_required
from .auth_views import send_invite
from .models import SECTIONS, Profile, Tenant, log

User = get_user_model()
COLOURWAYS = [("harbour", "Harbour (teal)"), ("graphite", "Graphite (amber)"), ("paper", "Paper (blue)"), ("midnight", "Midnight (dark navy)"), ("mist", "Graphite Mist (dark grey, pale blue)")]


class PersonForm(forms.Form):
    first_name = forms.CharField(max_length=150, help_text="Shown in the team list and the invite email.")
    last_name = forms.CharField(max_length=150, required=False, help_text="Optional.")
    email = forms.EmailField(help_text="They sign in with this. We email them a link to choose their own password.")

    def __init__(self, *a, editing=None, **kw):
        self.editing = editing
        super().__init__(*a, **kw)

    def clean_email(self):
        email = self.cleaned_data["email"].strip().lower()
        clash = User.objects.filter(Q(email__iexact=email) | Q(username__iexact=email))
        if self.editing:
            clash = clash.exclude(pk=self.editing.pk)
        if clash.exists():
            raise forms.ValidationError("That email already has a login. Each person needs their own email.")
        return email


class LoginForm(PersonForm):
    KINDS = [(Profile.ROLE_MEMBER, "Team member: sees the areas you choose"),
             (Profile.ROLE_CLIENT, "Client: sees only their own account (client portal)"),
             (Profile.ROLE_OWNER, "Owner: sees and changes everything, including logins")]
    role = forms.ChoiceField(label="Kind of login", choices=KINDS, widget=forms.RadioSelect,
                             initial=Profile.ROLE_MEMBER, help_text="Decides what they can see and change.")
    sections = forms.MultipleChoiceField(
        label="Areas they can see", required=False, widget=forms.CheckboxSelectMultiple,
        choices=[(k, f"{lbl}: {desc}") for k, lbl, desc in SECTIONS],
        help_text="Team members only. The dashboard is always visible; money figures on it need Money.")
    can_edit = forms.BooleanField(label="Can make changes (otherwise view only)", required=False,
                                  help_text="Team members only. Untick and they can look but not change anything.")
    account = forms.ModelChoiceField(label="Client account", queryset=None, required=False,
                                     help_text="Client logins only: the account whose data they see. Clients see "
                                               "the SMS sent to their numbers; Outbound SMS customers also see every "
                                               "SMS they sent, receipts, replies, balance and connection details.")
    allowed_ips = forms.CharField(
        label="Only allow sign-in from these IPs", required=False, max_length=500,
        help_text="Optional. This login only works from these IP addresses, separated by commas. A range like "
                  "203.0.113.0/24 works too. Leave blank to allow any address (the usual choice).")

    def clean_allowed_ips(self):
        from .iplock import tidy, validate_ip_list
        v = self.cleaned_data.get("allowed_ips", "")
        validate_ip_list(v)
        return tidy(v)

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        from crm.models import Account
        # This portal only: clients we pass SMS to, and Outbound SMS customers who send through us.
        self.fields["account"].queryset = Account.objects.filter(
            Q(is_client=True) | Q(wholesale_customer__isnull=False)).distinct()

    def clean(self):
        d = super().clean()
        if d.get("role") == Profile.ROLE_CLIENT and not d.get("account"):
            self.add_error("account", "Choose which client account this login sees.")
        if d.get("role") == Profile.ROLE_MEMBER and not d.get("sections"):
            self.add_error("sections", "Choose at least one area, or they'll only see an empty dashboard.")
        return d


def _create_login(request, tenant, data, role, **profile):
    with transaction.atomic():
        u = User(username=data["email"], email=data["email"], first_name=data["first_name"],
                 last_name=data.get("last_name", ""))
        u.set_unusable_password()
        u.save()
        Profile.objects.filter(user=u).update(tenant=tenant, role=role, invited_by=request.user, **profile)
        u.refresh_from_db()
    log(request.user, "login.create", u.email, tenant=tenant, role=role)
    link, emailed = send_invite(request, u, tenant.name)
    return u, link, emailed


def _show_link(request, user, link, emailed):
    if emailed:
        messages.success(request, f"Invite emailed to {user.email}.")
    else:
        request.session["invite_link"] = {"email": user.email, "link": link}


def _pop_link(request):
    return request.session.pop("invite_link", None)


# --- Portal owner: team and client logins ----------------------------------------------------

@owner_required
def team(request):
    t = request.tenant
    people = (Profile.objects.filter(tenant=t).select_related("user", "account")
              .order_by("role", "user__first_name", "user__email"))
    return render(request, "core/team.html", {
        "people": people, "nav": "team", "invite": _pop_link(request), "sections": dict(
            (k, lbl) for k, lbl, _ in SECTIONS)})


@owner_required
def team_edit(request, pk=None):
    t = request.tenant
    p = get_object_or_404(Profile.objects.select_related("user"), pk=pk, tenant=t) if pk else None
    initial = {}
    if p:
        initial = {"first_name": p.user.first_name, "last_name": p.user.last_name, "email": p.user.email,
                   "role": p.role, "sections": p.sections, "can_edit": p.can_edit, "account": p.account_id,
                   "allowed_ips": p.allowed_ips}
    form = LoginForm(request.POST or None, initial=initial, editing=p.user if p else None)
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        fields = {"sections": d["sections"] if d["role"] == Profile.ROLE_MEMBER else [],
                  "can_edit": d["can_edit"] if d["role"] == Profile.ROLE_MEMBER else False,
                  "account": d["account"] if d["role"] == Profile.ROLE_CLIENT else None,
                  "allowed_ips": d["allowed_ips"]}
        from .security import client_ip
        if p and p.user == request.user and d["allowed_ips"]:
            from .iplock import ip_allowed
            if not ip_allowed(d["allowed_ips"], client_ip(request)):
                form.add_error("allowed_ips", f"Your own address ({client_ip(request)}) isn't in the list, so you'd "
                                              f"lock yourself out. Add it, or leave the box blank.")
                return render(request, "core/team_form.html", {"form": form, "p": p, "nav": "team"})
        if p:
            if p.user == request.user and d["role"] != Profile.ROLE_OWNER:
                messages.error(request, "You can't change your own login away from owner. Ask another owner.")
                return redirect("team")
            u = p.user
            changed_email = u.email != d["email"]
            u.first_name, u.last_name, u.email, u.username = d["first_name"], d["last_name"], d["email"], d["email"]
            u.save()
            Profile.objects.filter(pk=p.pk).update(role=d["role"], **fields)
            log(request.user, "login.update", u.email, role=d["role"])
            messages.success(request, f"Saved {u.email}." + (" They now sign in with the new email." if changed_email else ""))
        else:
            u, link, emailed = _create_login(request, t, d, d["role"], **fields)
            _show_link(request, u, link, emailed)
        return redirect("team")
    return render(request, "core/team_form.html", {"form": form, "p": p, "nav": "team"})


@owner_required
@require_POST
def team_action(request, pk):
    p = get_object_or_404(Profile.objects.select_related("user"), pk=pk, tenant=request.tenant)
    return _account_action(request, p, "team")


def _account_action(request, p, back, **kw):
    u, action = p.user, request.POST.get("action")
    if action in ("disable", "enable"):
        if u == request.user:
            messages.error(request, "You can't disable your own login.")
            return redirect(back, **kw)
        if action == "disable" and p.role == Profile.ROLE_OWNER and not Profile.objects.filter(
                tenant=p.tenant, role=Profile.ROLE_OWNER, user__is_active=True).exclude(pk=p.pk).exists():
            messages.error(request, "That's the portal's only owner. Make someone else an owner first.")
            return redirect(back, **kw)
        u.is_active = action == "enable"
        u.save(update_fields=["is_active"])
        messages.success(request, f"{u.email} {'can sign in again' if u.is_active else 'can no longer sign in'}.")
    elif action == "invite":
        link, emailed = send_invite(request, u, p.tenant.name)
        _show_link(request, u, link, emailed)
    elif action == "reset_2fa":
        Profile.objects.filter(pk=p.pk).update(totp_enabled=False, totp_secret="", totp_last_step=0)
        messages.success(request, f"Two-factor turned off for {u.email}. They can set it up again on their Security page.")
    log(request.user, f"login.{action}", u.email, tenant=p.tenant_id)
    return redirect(back, **kw)


class PortalSettingsForm(forms.ModelForm):
    class Meta:
        model = Tenant
        fields = ["name", "company_name", "company_details", "billing_email", "default_currency", "vat_rate",
                  "time_zone", "keep_records_months", "colourway"]
        labels = {"name": "Portal name", "company_name": "Company legal name",
                  "company_details": "Company details for statements and invoices",
                  "billing_email": "Billing reply-to email", "colourway": "Colour scheme",
                  "default_currency": "Default currency"}
        help_texts = {"name": "What the portal is called at the top of every page.",
                      "company_name": "Your registered company name, printed on statements and invoices.",
                      "company_details": "Printed at the top of statements and invoices.",
                      "billing_email": "Replies to statement and invoice emails go here.",
                      "default_currency": "Used where an account has no currency of its own, and for Outbound "
                                          "SMS balances and rates. Changing it later doesn't convert balances "
                                          "already held.",
                      "vat_rate": "Added to every invoice you send suppliers, e.g. 20 for UK VAT. 0 = no VAT line. "
                                  "Set an account's own rate on the account (More options).",
                      "time_zone": "Where your days and months start and end: dashboards, records, statements "
                                   "and invoices all use it.",
                      "keep_records_months": "How long each single SMS and call record stays here. Older ones are "
                                             "cleared automatically, a whole month at a time. Invoices, "
                                             "statements and each month's totals are kept for good.",
                      "colourway": "The portal's colours. Each person can change their own view."}
        widgets = {"company_details": forms.Textarea(attrs={"rows": 6, "placeholder": (
            "Address\nCompany number, VAT number\nBank: name, account name, sort code, account number, IBAN, SWIFT")}),
            "colourway": forms.Select(choices=COLOURWAYS)}

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        # A named list instead of typing a 3-letter code.
        from core.models import Currency
        current = self.initial.get("default_currency")
        choices = [(c.code, f"{c.code}: {c.name}") for c in Currency.objects.all()]
        if current and current not in {c for c, _ in choices}:
            choices.insert(0, (current, current))
        f = self.fields["default_currency"]
        self.fields["default_currency"] = forms.ChoiceField(choices=choices, label=f.label, help_text=f.help_text)
        from core.timezones import choices as tz_choices
        f = self.fields["time_zone"]
        self.fields["time_zone"] = forms.ChoiceField(choices=tz_choices(), label="Time zone", help_text=f.help_text)


@owner_required
def cleared_totals(request):
    """CSV of the monthly totals kept for months whose single records were cleared."""
    from django.http import HttpResponse
    from core import retention
    resp = HttpResponse(retention.totals_csv(request.tenant), content_type="text/csv")
    resp["Content-Disposition"] = 'attachment; filename="Cleared months totals.csv"'
    return resp


@owner_required
def portal_settings(request):
    form = PortalSettingsForm(request.POST or None, instance=request.tenant)
    if request.method == "POST" and form.is_valid():
        from .audit import form_changes
        changes = form_changes(form)
        form.save()
        log(request.user, "portal.settings", request.tenant, changes=changes)
        messages.success(request, "Saved. New statements and invoices use these details.")
        return redirect("portal_settings")
    return render(request, "core/portal_settings.html", {"form": form, "nav": "portal_settings"})


# --- Platform admin: portals -----------------------------------------------------------------

class NewPortalForm(PersonForm):
    portal = forms.CharField(label="Portal name", max_length=120, help_text="Usually the customer's company name.")
    colourway = forms.ChoiceField(label="Colour scheme", choices=COLOURWAYS,
                                  help_text="The portal's colours. Each person can change their own view.")

    field_order = ["portal", "colourway", "first_name", "last_name", "email"]

    def clean_portal(self):
        name = self.cleaned_data["portal"].strip()
        if Tenant.objects.filter(name__iexact=name).exists():
            raise forms.ValidationError("There's already a portal with that name.")
        return name


class PortalForm(forms.ModelForm):
    class Meta:
        model = Tenant
        fields = ["name", "active", "colourway", "company_name", "assistant_enabled", "ai_plan", "ai_imports",
                  "ai_markup_percent", "assistant_daily_limit"]
        labels = {"active": "Active (untick to suspend: nobody in it can sign in)"}

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        for f in ("assistant_daily_limit", "ai_plan", "ai_markup_percent"):
            self.fields[f].required = False

    def clean_ai_plan(self):
        return self.cleaned_data.get("ai_plan") or self.instance.ai_plan

    def clean_ai_markup_percent(self):
        v = self.cleaned_data.get("ai_markup_percent")
        return self.instance.ai_markup_percent if v is None else v

    def clean_assistant_daily_limit(self):
        v = self.cleaned_data.get("assistant_daily_limit")
        return self.instance.assistant_daily_limit if v is None else v
        widgets = {"colourway": forms.Select(choices=COLOURWAYS)}


@platform_admin_required
def platform(request):
    portals = Tenant.objects.annotate(
        n_logins=Count("profiles", filter=Q(profiles__user__is_active=True)),
        n_owners=Count("profiles", filter=Q(profiles__role=Profile.ROLE_OWNER))).order_by("name")
    form = NewPortalForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        t = Tenant.objects.create(name=d["portal"], company_name=d["portal"], colourway=d["colourway"])
        u, link, emailed = _create_login(request, t, d, Profile.ROLE_OWNER)
        log(request.user, "portal.create", t, tenant=t)
        messages.success(request, f"Created {t}. It's empty until {u.email} signs in and sets it up.")
        _show_link(request, u, link, emailed)
        return redirect("platform_portals")
    return render(request, "core/platform.html", {"portals": portals, "form": form, "invite": _pop_link(request),
                                                  "nav": "platform_portals"})


@platform_admin_required
def platform_portal(request, pk):
    t = get_object_or_404(Tenant, pk=pk)
    form = PortalForm(request.POST or None, instance=t, prefix="p")
    owner_form = PersonForm(request.POST or None, prefix="o")
    if request.method == "POST":
        if request.POST.get("action") == "save" and form.is_valid():
            form.save()
            log(request.user, "portal.update", t, tenant=t, active=t.active)
            messages.success(request, f"Saved {t}." + ("" if t.active else " It's suspended: nobody in it can sign in."))
            return redirect("platform_portal", pk=t.pk)
        if request.POST.get("action") == "add_owner" and owner_form.is_valid():
            u, link, emailed = _create_login(request, t, owner_form.cleaned_data, Profile.ROLE_OWNER)
            _show_link(request, u, link, emailed)
            return redirect("platform_portal", pk=t.pk)
    owners = Profile.objects.filter(tenant=t, role=Profile.ROLE_OWNER).select_related("user")
    with tenancy.use_tenant(t):  # counts only, never the data itself
        from crm.models import Account
        from inventory.models import Number
        size = {"accounts": Account.objects.count(), "numbers": Number.objects.count()}
        from assistant.models import Conversation, monthly_ai_bill
        month = timezone.localtime().replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        chats = list(Conversation.objects.filter(started_at__gte=month))
        size["ai_chats"], size["ai_cost"] = len(chats), sum(c.cost_usd for c in chats)
    ai_bill = monthly_ai_bill(t)
    return render(request, "core/platform_portal.html", {
        "t": t, "form": form, "owner_form": owner_form, "owners": owners, "size": size,
        "n_logins": Profile.objects.filter(tenant=t).count(), "invite": _pop_link(request), "nav": "platform_portals",
        "ai_bill": ai_bill,
        "health": next((r for r in monitor.portal_rows() if r["t"].pk == t.pk), None)})


@platform_admin_required
@require_POST
def platform_owner_action(request, pk, profile_pk):
    p = get_object_or_404(Profile.objects.select_related("user", "tenant"), pk=profile_pk, tenant_id=pk,
                          role=Profile.ROLE_OWNER)
    return _account_action(request, p, "platform_portal", pk=pk)
