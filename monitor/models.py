"""Bind-down alerts and health monitoring.

Every minute `manage.py check_alerts --loop` looks at every bind (SMPP logins to us, our SMSC binds,
our vendor binds) and at the background processes that report their status. When a connection that
has worked before stays down for the portal's chosen delay, the portal's owners (and the platform
admin) are told by email and, optionally, a webhook. They are told again when it comes back.

These tables are not TenantOwned: the checker runs across portals, and platform-level rows (the
platform admin's settings, alerts about our own processes) have no portal. Views must always filter
by ``tenant=request.tenant``.
"""
from django.db import models

from core.tenancy import TenantOwned

DELAYS = [(1, "1 minute"), (2, "2 minutes"), (3, "3 minutes"), (5, "5 minutes"), (10, "10 minutes"),
          (15, "15 minutes"), (30, "30 minutes")]


DROP_PERCENTS = [(5, "5% or more"), (10, "10% or more"), (15, "15% or more"), (20, "20% or more"),
                 (25, "25% or more"), (30, "30% or more"), (40, "40% or more"), (50, "50% or more"), (60, "60% or more"),
                 (75, "75% or more"), (90, "90% or more")]


class AlertSettings(models.Model):
    """One row per portal, plus one row with no portal for the platform admin."""

    tenant = models.OneToOneField("core.Tenant", null=True, blank=True, on_delete=models.CASCADE,
                                  related_name="alert_settings")
    enabled = models.BooleanField(
        "Send alerts", default=True,
        help_text="Tell you when one of your connections drops and when it comes back. Untick to stop all alerts.")
    email_owners = models.BooleanField(
        "Email the portal owners", default=True,
        help_text="Send alerts to the email address of every owner login in this portal.")
    extra_emails = models.CharField(
        "Also email", max_length=400, blank=True,
        help_text="Other addresses to alert, such as a shared NOC inbox. Separate several with commas. Optional.")
    webhook_url = models.URLField(
        "Webhook address", max_length=400, blank=True,
        help_text="Optional. An https address we post each alert to, such as a Slack, Discord or Teams incoming "
                  "webhook, so alerts can reach a chat channel or phone app. Leave blank for email only.")
    telegram_bot_token = models.CharField(
        "Telegram bot token", max_length=100, blank=True,
        help_text="Optional. Alerts straight to a Telegram chat, no email account needed. Make a bot by messaging "
                  "@BotFather in Telegram (/newbot) and paste the token it gives you, like 123456789:AAE... "
                  "Kept secret: it's never shown again. Leave blank to keep the saved one.")
    telegram_offset = models.BigIntegerField(default=0, editable=False,
                                             help_text="The last Telegram update read by the AI help chat.")
    telegram_chat_id = models.CharField(
        "Telegram chat ID", max_length=40, blank=True,
        help_text="Where the bot posts: your chat or group's ID (a number, groups start with -) or a public "
                  "channel's @name. Add the bot to the group first. Send a test alert below to check.")
    traffic_alerts = models.BooleanField(
        "Also alert on traffic drops and delivery errors", default=False,
        help_text="Optional. Off: only connections that drop are alerted. On: we also tell you (at most once a day "
                  "each) when a Supplier's or Client's traffic falls by the amount chosen under Needs attention, "
                  "or when far more SMS than usual fail. Checked every 15 minutes. Money and margins are never "
                  "sent.")
    down_after = models.PositiveSmallIntegerField(
        "Alert when down for", default=3, choices=DELAYS,
        help_text="How long a connection must stay down before we alert. Short drops that fix themselves "
                  "(for example the other side restarting) don't send anything.")
    send_recovered = models.BooleanField(
        "Tell me when it's back", default=True,
        help_text="Send a second alert when a connection that was reported down is connected again.")
    all_portals = models.BooleanField(
        "Every portal's binds too", default=True,
        help_text="Platform admin only. Also get every portal's bind alerts, not just alerts about the "
                  "platform's own processes.")

    # What the dashboard's "Needs attention" box counts as a traffic drop (core.attention).
    drop_percent = models.PositiveSmallIntegerField(
        "Flag a drop of", default=30, choices=DROP_PERCENTS,
        help_text="A supplier or client is flagged when its traffic in the last 24 hours is this much lower than "
                  "both the 24 hours before and the same 24 hours a week ago (a quiet weekend that matches "
                  "last weekend isn't a drop). A day too quiet to judge is left out of the comparison.")
    drop_min_sms = models.PositiveIntegerField(
        "Only when it usually sends at least (SMS)", default=100,
        help_text="Ignore companies that sent fewer SMS than this in the day we compare against, so a quiet "
                  "test account going from 6 to 2 doesn't fill the box.")
    drop_min_minutes = models.PositiveIntegerField(
        "Only when it usually carries at least (voice minutes)", default=30,
        help_text="The same floor for calls, in billed minutes.")

    def __str__(self):
        return f"Alert settings for {self.tenant or 'the platform'}"

    @classmethod
    def for_tenant(cls, tenant):
        if tenant is None:
            return cls.for_platform()
        obj, _ = cls.objects.get_or_create(tenant=tenant)
        return obj

    @classmethod
    def for_platform(cls):
        obj = cls.objects.filter(tenant__isnull=True).order_by("pk").first()
        return obj or cls.objects.create(tenant=None)

    def addresses(self):
        return [a.strip() for a in self.extra_emails.replace(";", ",").split(",") if a.strip()]


class Watch(models.Model):
    """What the checker last saw for one bind or process, and whether it has alerted about it."""

    key = models.CharField(max_length=60, unique=True)  # "smpp_user:12", "smsc:3", "component:smpp"
    tenant = models.ForeignKey("core.Tenant", null=True, blank=True, on_delete=models.CASCADE, related_name="+")
    label = models.CharField(max_length=300)
    up = models.BooleanField(default=False)
    since = models.DateTimeField()             # when it last changed between up and down
    ever_up = models.BooleanField(default=False)  # never alert about a bind that has never connected
    alerted = models.BooleanField(default=False)  # a "down" alert went out and no "back up" yet
    flapping = models.BooleanField(default=False)
    drops = models.JSONField(default=list, blank=True)  # times it went down in the last hour
    checked_at = models.DateTimeField(null=True, blank=True)

    def __str__(self):
        return self.label


class AlertEvent(models.Model):
    DOWN, UP, FLAPPING, STEADY, TEST, TRAFFIC = "down", "up", "flapping", "steady", "test", "traffic"
    KINDS = [(DOWN, "Down"), (UP, "Back up"), (FLAPPING, "Keeps dropping"), (STEADY, "Steady again"),
             (TEST, "Test"), (TRAFFIC, "Traffic")]

    at = models.DateTimeField(auto_now_add=True, db_index=True)
    tenant = models.ForeignKey("core.Tenant", null=True, blank=True, on_delete=models.CASCADE, related_name="+")
    kind = models.CharField(max_length=8, choices=KINDS)
    label = models.CharField(max_length=300)
    detail = models.CharField(max_length=300, blank=True)
    sent_to = models.CharField(max_length=600, blank=True)
    error = models.CharField(max_length=300, blank=True)

    class Meta:
        ordering = ["-at", "-pk"]

    def __str__(self):
        return f"{self.get_kind_display()}: {self.label}"


class BindEvent(TenantOwned):
    """Connection history: every time a bind connects or drops, and every refused SMPP login,
    with the reason. Kept for 90 days. Answers "why did my bind drop at 3 AM?"."""

    SMPP_USER, SMSC, VENDOR_BIND, CLIENT_SMSC = "smpp_user", "smsc", "vendor_bind", "client_smsc"
    KINDS = [(SMPP_USER, "SMPP login to us"), (SMSC, "Our bind to their SMSC"), (VENDOR_BIND, "Our bind to a vendor"),
             (CLIENT_SMSC, "Our bind to a client's server")]
    UP, DOWN, REFUSED = "up", "down", "refused"
    EVENTS = [(UP, "Connected"), (DOWN, "Dropped"), (REFUSED, "Login refused")]

    at = models.DateTimeField(db_index=True)
    account = models.ForeignKey("crm.Account", on_delete=models.CASCADE, related_name="bind_events")
    kind = models.CharField(max_length=12, choices=KINDS)
    bind_id = models.PositiveIntegerField()
    label = models.CharField(max_length=200)
    event = models.CharField(max_length=8, choices=EVENTS)
    reason = models.CharField(max_length=300, blank=True)
    ip = models.CharField(max_length=60, blank=True)
    code = models.CharField(max_length=24, blank=True, help_text="Protocol code behind it, e.g. smpp:0x0E")

    class Meta:
        ordering = ["-at", "-pk"]
        indexes = [models.Index(fields=["kind", "bind_id", "at"])]

    def __str__(self):
        return f"{self.label}: {self.get_event_display()}"


class IntentionalLoss(TenantOwned):
    """A route someone has said loses money on purpose, so "Needs attention" stops flagging it.
    channel: sms (numbers traffic), voice, or outbound (outbound SMS, which also has a country)."""

    CHANNELS = [("sms", "SMS to our numbers"), ("voice", "Calls"), ("outbound", "Outbound SMS")]
    channel = models.CharField(max_length=8, choices=CHANNELS)
    supplier = models.ForeignKey("crm.Account", on_delete=models.CASCADE, related_name="+")
    client = models.ForeignKey("crm.Account", null=True, blank=True, on_delete=models.CASCADE, related_name="+")
    country = models.ForeignKey("core.Country", null=True, blank=True, on_delete=models.CASCADE, related_name="+")
    marked_by = models.ForeignKey("auth.User", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    marked_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-marked_at"]

    def key(self):
        return (self.channel, self.supplier_id, self.client_id, self.country_id)

    def __str__(self):
        return f"{self.supplier} to {self.client or '?'} ({self.get_channel_display()})"


class DropWatch(TenantOwned):
    """One login's own "tell me if it drops X%" (Jaden, 2026-12-21): a boss tells the AI "let me know if
    Kestrel drops 5%" and it's kept here. Only changes what that login is told (Needs attention and the
    AI's traffic answers for them); the portal's own setting stays for everyone else.
    No account and no country = all of their traffic. Needs attention compares whole Suppliers/Clients, so
    it only uses rules without a country; traffic_changes uses all of them."""
    user = models.ForeignKey("auth.User", on_delete=models.CASCADE, related_name="drop_watches")
    account = models.ForeignKey("crm.Account", null=True, blank=True, on_delete=models.CASCADE,
                                related_name="+", help_text="Only this Supplier or Client.")
    country = models.ForeignKey("core.Country", null=True, blank=True, on_delete=models.CASCADE,
                                related_name="+", help_text="Only traffic to this country.")
    percent = models.PositiveSmallIntegerField(help_text="Tell me when it drops this much (1 to 90%).")
    created_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["user", "account", "country"], nulls_distinct=False,
                                               name="monitor_dropwatch_one_per_scope")]

    def scope(self):
        parts = [self.account.title if self.account_id else None, self.country.name if self.country_id else None]
        return " to ".join(p for p in parts if p) or "all traffic"
