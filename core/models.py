"""Shared lookups and user roles.

These mirror the settings screens of the original platform (Currencies,
Number Types, Payment Terms, Times Of Day) so billing behaves the same way.
"""
from django.conf import settings
from django.db import models

from .iplock import validate_ip_list
from .validators import VAT_PERCENT


class Country(models.Model):
    name = models.CharField(max_length=100, unique=True)
    iso2 = models.CharField(max_length=2, blank=True)
    dial_code = models.CharField(max_length=8, blank=True, help_text="E.g. 44 for the UK")
    continent = models.CharField(max_length=20, blank=True)

    class Meta:
        ordering = ["name"]
        verbose_name_plural = "countries"

    def __str__(self):
        return self.name


class Currency(models.Model):
    code = models.CharField(max_length=3, unique=True)
    name = models.CharField(max_length=40)
    symbol = models.CharField(max_length=4, blank=True)

    class Meta:
        ordering = ["code"]
        verbose_name_plural = "currencies"

    def __str__(self):
        return self.code


def portal_default_currency():
    """The current portal's default currency, to pre-fill new accounts and billing groups."""
    from .tenancy import current_id
    tid = current_id()
    code = Tenant.objects.filter(pk=tid).values_list("default_currency", flat=True).first() if tid else None
    return Currency.objects.filter(code=code or "GBP").first()


class NumberType(models.Model):
    title = models.CharField(max_length=60, unique=True)

    def __str__(self):
        return self.title


class PaymentTerms(models.Model):
    """How often an account is invoiced and how long it has to pay. E.g. "30/45": invoiced monthly,
    due 45 days after the month ends. interval_1 is the old platform's billing interval in days; the
    invoice cycle now comes from `cycle`."""

    MONTHLY, WEEKLY = "monthly", "weekly"
    CYCLES = [(MONTHLY, "Monthly (one invoice per calendar month)"),
              (WEEKLY, "Weekly (one invoice per week, Monday to Sunday)")]

    title = models.CharField(max_length=30, unique=True, help_text="The short name shown in lists, e.g. 30/45.")
    cycle = models.CharField("Invoice", max_length=8, choices=CYCLES, default=MONTHLY,
                             help_text="How often invoices and statements are made for accounts on these terms.")
    interval_1 = models.PositiveIntegerField(default=30)
    interval_2 = models.PositiveIntegerField(
        "Pay within (days)", default=30,
        help_text="Days after the period ends that payment is due. Printed on each invoice as its due date.")

    class Meta:
        ordering = ["title"]
        verbose_name_plural = "payment terms"

    def __str__(self):
        # Never just "30/45": say what it means wherever it shows up in a dropdown.
        how = "weekly" if self.cycle == self.WEEKLY else "monthly"
        days = "day" if self.interval_2 == 1 else "days"
        return f"{self.title}: invoiced {how}, pay within {self.interval_2} {days}"


class TimeOfDay(models.Model):
    """Rate band. For SMS everything normally uses "All Times"."""

    title = models.CharField(max_length=30, unique=True)
    days = models.CharField(max_length=40, default="Mon-Sun")
    start_time = models.TimeField(null=True, blank=True)
    end_time = models.TimeField(null=True, blank=True)

    def __str__(self):
        return self.title


KEEP_RECORDS = [(3, "3 months"), (6, "6 months"), (12, "12 months"), (24, "2 years"), (36, "3 years"),
                (0, "Forever (never cleared)")]


class Tenant(models.Model):
    """One portal: a separate business on this switch, with its own suppliers, clients, numbers,
    traffic and logins. Every business record points at exactly one portal (see core.tenancy)."""

    name = models.CharField(max_length=120, unique=True, help_text="Shown at the top of the portal.")
    active = models.BooleanField(default=True, help_text="Suspended portals can't sign in. Traffic keeps flowing.")
    colourway = models.CharField(max_length=12, default="harbour", help_text="Default colour scheme for the portal.")
    # Printed on this portal's statements and invoices, and used for its emails.
    company_name = models.CharField(max_length=120, blank=True, help_text="Legal name on statements and invoices.")
    company_details = models.TextField(
        blank=True, help_text="Address, company and VAT numbers, and the bank details suppliers should pay "
                              "into. Printed on every statement and invoice.")
    billing_email = models.EmailField(blank=True, help_text="Replies to statement emails go here.")
    default_currency = models.CharField(max_length=3, default="GBP")
    vat_rate = models.DecimalField(
        "VAT on invoices (%)", max_digits=5, decimal_places=2, default=0, validators=VAT_PERCENT,
        help_text="Added to every invoice this portal sends its suppliers, e.g. 20 for UK VAT. 0 = no VAT "
                  "line. An account can have its own rate.")
    time_zone = models.CharField(
        max_length=40, default="Europe/London",
        help_text="Where days and months start and end for this portal: dashboards, records, statements "
                  "and invoices.")
    keep_records_months = models.PositiveSmallIntegerField(
        "Keep detailed records for", default=12, choices=KEEP_RECORDS,
        help_text="How long each single SMS and call record stays in this portal. Older ones are cleared "
                  "automatically, a whole month at a time. Invoices, statements and each month's totals are "
                  "kept for good.")
    records_cleared_before = models.DateField(null=True, blank=True, editable=False)  # set by core.retention
    assistant_enabled = models.BooleanField(
        "Ask anything chat", default=False,
        help_text="Shows the Ask anything chat on every page (and Ask for help): an AI that reads this portal's "
                  "live data, answers questions and prepares changes that only happen when someone confirms. "
                  "Each question is charged to the portal's AI bill.")
    ai_plan = models.CharField(
        "AI plan", max_length=10, default="basic",
        choices=[("basic", "Basic (Claude Haiku 5.5)"), ("standard", "Standard (Claude Sonnet 5.6)"),
                 ("premium", "Premium (Claude Opus 5.6)")],
        help_text="Which Claude answers this portal's Ask anything chat. Basic is the cheapest and fine for "
                  "look-ups; Standard and Premium are better at long investigations and cost more per question.")
    ai_imports = models.BooleanField(
        "AI for imports", default=True,
        help_text="When an uploaded file's columns don't match by name, AI matches them (always on the Basic "
                  "model: a fraction of a cent per file). Works even when the chat is off.")
    ai_markup_percent = models.PositiveSmallIntegerField(
        "AI markup %", default=0,
        help_text="Added on top of the AI cost when working out what to charge this portal each month. 0 charges "
                  "the cost as it is.")
    assistant_daily_limit = models.PositiveIntegerField(
        "AI help chats per day", default=100,
        help_text="New AI chats this portal can start each day, so a stuck script can't run up a bill.")
    claude_connector = models.BooleanField(
        "Claude connector", default=True,
        help_text="Lets people in this portal connect their own Claude to it (Help, Claude connector). Each "
                  "login only gets its own rights, and every change needs a yes first.")
    ai_routing_changes = models.BooleanField(
        "AI may prepare routing changes", default=False,
        help_text="Off: AI (the Ask anything chat and connected Claudes) only gives routing advice and the money "
                  "in/out. On: it can also prepare a routing change (which Client a route goes via, its share or "
                  "order), showing money per SMS before and after. Nothing changes until someone presses Confirm, "
                  "and every change can be undone.")
    claude_read_only = models.BooleanField(
        "Claude can only read", default=False,
        help_text="Connected Claudes can look things up but can't prepare or make any change, whatever the login's "
                  "own rights.")
    claude_private_data = models.BooleanField(
        "Claude sees phone numbers and SMS text", default=False,
        help_text="Off: the people's phone numbers in SMS and call records are partly hidden from Claude, and SMS "
                  "text is not shown at all. Your own numbers, binds and companies are always visible.")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name

    @property
    def legal_name(self):
        return self.company_name or self.name


# What a team member can be given. Owners and the portal's own clients don't use these.
SECTIONS = [
    ("customers", "Customers", "Suppliers, clients and their binds"),
    ("numbers", "Numbers", "Billing groups, numbers and allocation"),
    ("sms", "SMS", "SMS records, live ticker and blocking rules"),
    ("voice", "Voice", "Call records"),
    ("wholesale", "Wholesale", "Wholesale traffic, routes and vendors"),
    ("money", "Financials", "Rates, due in / due out, stats, statements and invoices"),
]
SECTION_KEYS = [k for k, _, _ in SECTIONS]


class Profile(models.Model):
    ROLE_OWNER = "owner"
    ROLE_MEMBER = "member"
    ROLE_CLIENT = "client"
    ROLES = [(ROLE_OWNER, "Owner"), (ROLE_MEMBER, "Team member"), (ROLE_CLIENT, "Client portal")]

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="profile")
    tenant = models.ForeignKey(Tenant, null=True, blank=True, on_delete=models.CASCADE, related_name="profiles",
                               help_text="The portal this login belongs to. Empty only for platform admins.")
    role = models.CharField(max_length=10, choices=ROLES, default=ROLE_MEMBER)
    sections = models.JSONField(default=list, blank=True, help_text="Team members: the areas they can see.")
    can_edit = models.BooleanField(default=False, help_text="Team members: can change things, not only view.")
    account = models.ForeignKey(
        "crm.Account", null=True, blank=True, on_delete=models.CASCADE,
        help_text="Set for client portal users: they only see this account's data.",
    )
    colourway = models.CharField(max_length=12, blank=True, help_text="Blank = the portal's colour scheme.")
    layout = models.CharField(max_length=12, default="sidebar")
    # Two-factor sign-in (authenticator app, RFC 6238). The secret is base32.
    allowed_ips = models.CharField(
        max_length=500, blank=True, validators=[validate_ip_list],
        help_text="Optional. This login only works from these IP addresses or ranges. Blank = any address.")
    totp_secret = models.CharField(max_length=64, blank=True)
    totp_enabled = models.BooleanField(default=False)
    totp_last_step = models.BigIntegerField(default=0)  # stops a code being used twice
    invited_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name="+")
    # Record of agreeing to the Terms and Conditions (core/terms.py): which version, when, from where.
    terms_version = models.CharField(max_length=20, blank=True)
    terms_accepted_at = models.DateTimeField(null=True, blank=True)
    terms_ip = models.GenericIPAddressField(null=True, blank=True)

    def __str__(self):
        return f"{self.user} ({self.role})"


class LoginAttempt(models.Model):
    """Failed and successful sign-ins, for lockout and the security log."""

    at = models.DateTimeField(auto_now_add=True, db_index=True)
    username = models.CharField(max_length=150, db_index=True)
    ip = models.GenericIPAddressField(null=True, blank=True, db_index=True)
    ok = models.BooleanField(default=False)
    stage = models.CharField(max_length=10, default="password")  # password, code

    class Meta:
        ordering = ["-at"]


class ActivityLog(models.Model):
    """Every change made through the UI, API or assistant."""

    at = models.DateTimeField(auto_now_add=True, db_index=True)
    tenant = models.ForeignKey(Tenant, null=True, blank=True, on_delete=models.CASCADE, related_name="+")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL)
    via = models.CharField(max_length=10, default="ui")  # ui, api, assistant, system
    action = models.CharField(max_length=60)
    target = models.CharField(max_length=200, blank=True)
    detail = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["-at"]


def log(user, action, target="", via="ui", tenant=None, **detail):
    from .tenancy import current_id
    ActivityLog.objects.create(
        tenant_id=getattr(tenant, "pk", tenant) or current_id(),
        user=user if getattr(user, "is_authenticated", False) else None,
        via=via, action=action, target=str(target)[:200], detail=detail,
    )


class ServiceBeat(models.Model):
    """The last time each background service said "I'm alive". Platform-wide, not per portal.

    Each long-running process (forwarding worker, SMPP server, wholesale router, statements,
    bind-status check) calls core.monitor.beat() as it works. The master admin page turns a
    beat that is too old into "Not responding"."""

    name = models.CharField(max_length=30, unique=True)
    last_beat = models.DateTimeField()
    started_at = models.DateTimeField(null=True, blank=True)
    note = models.CharField(max_length=200, blank=True)

    def __str__(self):
        return self.name


class SystemEvent(models.Model):
    """A problem the platform hit: an error in a page, a background service or a bind.
    Platform-wide (not a portal's data); shown to the platform admin under Errors."""

    ERROR, WARNING = "error", "warning"
    at = models.DateTimeField(auto_now_add=True, db_index=True)
    level = models.CharField(max_length=10, default=ERROR)
    source = models.CharField(max_length=60)      # logger or service name, e.g. "smpp", "web"
    message = models.CharField(max_length=500)
    detail = models.TextField(blank=True)         # traceback, trimmed
    tenant = models.ForeignKey(Tenant, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")

    class Meta:
        ordering = ["-at"]
