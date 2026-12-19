"""Number allocations, Jaden's "womble protocol".

The job: find which number ranges really get a Supplier's traffic and deliver for a Client.

1. Seeds. Look at what a Supplier sent us today (its sent-back sample included, when "Keep a record" is on)
   and group the destinations by 100k block (all digits but the last 5). The busiest blocks are the seeds.
2. A run. For one Client: in each seed's 100k block, one random number from every 1,000 block (100 per
   seed). Every Client gets different blocks from every other Client, and never a number the switch already
   holds or an earlier run picked.
3. Load. After the person presses Load, the numbers go into billing groups under the Supplier and are
   allocated to the Client at the run's rate.
4. Hits and expanding. A hit is an SMS from the Supplier to one of these numbers that the Client took. With
   "Expand on a hit" on, the whole 10,000 block around the number is allocated to the same Client at the
   same rate, skipping numbers already held (womble/services.py, run by `manage.py womble_watch --loop`).
"""
from django.db import models

from core.tenancy import TenantOwned


class WombleSettings(TenantOwned):
    """One row per portal."""

    auto_expand = models.BooleanField(
        "Expand on a hit", default=False,
        help_text="When one of a run's numbers gets an SMS that the Client took, give that Client the whole "
                  "10,000 block around it at the same rate, straight away. Numbers already held are skipped.")
    hits_checked_until = models.DateTimeField(null=True, blank=True,
                                              help_text="SMS received up to here have been checked for hits.")
    daily = models.BooleanField(
        "Run every day", default=False,
        help_text="Once a day, look at the chosen Supplier's last 24 hours, find every app (sender ID) seen more "
                  "often than the minimum, and build, load and allocate new ranges for each Client listed below.")
    daily_supplier = models.ForeignKey("crm.Account", null=True, blank=True, on_delete=models.SET_NULL,
                                       related_name="+", verbose_name="Supplier to watch",
                                       help_text="Whose traffic the daily run looks at (for now MMD).")
    daily_hour = models.PositiveSmallIntegerField(
        "Hour (UTC)", default=6, help_text="The hour of the day, in UTC, when the daily run happens (0-23).")
    min_sid_count = models.PositiveIntegerField(
        "Minimum SMS per app", default=5,
        help_text="An app (sender ID) gets ranges only when it was seen MORE than this many times that day.")
    seeds_per_client = models.PositiveIntegerField(
        "Ranges per Client per day", default=30,
        help_text="How many 100k ranges each Client gets per daily run. 30 ranges = 3,000 numbers.")
    last_daily = models.DateField(null=True, blank=True, help_text="The day the daily run last happened (UTC).")

    class Meta:
        verbose_name_plural = "womble settings"
        constraints = [models.UniqueConstraint(fields=["tenant"], name="womble_settings_one_per_portal")]


class WombleClient(TenantOwned):
    """A Client the daily run builds ranges for, with its rate and the apps it prefers."""

    client = models.ForeignKey("crm.Account", on_delete=models.CASCADE, related_name="+")
    rate_out = models.DecimalField("Money out per SMS", max_digits=10, decimal_places=5,
                                   help_text="What we pay this Client per SMS to these numbers.")
    apps = models.CharField(
        "Preferred apps", max_length=300, blank=True,
        help_text="Sender IDs this Client asked for, comma separated (e.g. TikTok, PayPal). Ranges with these apps "
                  "go to this Client first. Blank = any app.")
    active = models.BooleanField(default=True, help_text="Untick to stop the daily run building for this Client.")

    class Meta:
        ordering = ["client__title"]
        constraints = [models.UniqueConstraint(fields=["tenant", "client"], name="womble_client_once")]

    def __str__(self):
        return str(self.client)

    def app_list(self):
        return [a.strip().lower() for a in self.apps.split(",") if a.strip()]


class WombleRun(TenantOwned):
    BUILD, EXPAND = "build", "expand"
    KINDS = [(BUILD, "New ranges"), (EXPAND, "10k block after a hit")]
    DRAFT, LOADED, CANCELLED = "draft", "loaded", "cancelled"
    STATUSES = [(DRAFT, "Draft: not loaded"), (LOADED, "Loaded and allocated"), (CANCELLED, "Cancelled")]

    kind = models.CharField(max_length=6, choices=KINDS, default=BUILD)
    status = models.CharField(max_length=9, choices=STATUSES, default=DRAFT, db_index=True)
    supplier = models.ForeignKey("crm.Account", on_delete=models.PROTECT, related_name="+")
    client = models.ForeignKey("crm.Account", on_delete=models.PROTECT, related_name="+")
    currency = models.ForeignKey("core.Currency", on_delete=models.PROTECT)
    rate_in = models.DecimalField(max_digits=10, decimal_places=5,
                                  help_text="Money in: what the Supplier pays us per SMS to these numbers.")
    rate_out = models.DecimalField(max_digits=10, decimal_places=5,
                                   help_text="Money out: what we pay the Client per SMS.")
    per_block = models.PositiveIntegerField(default=1000,
                                            help_text="One number from every block of this size (1,000 = 100 per seed).")
    traffic_from = models.DateTimeField(help_text="Seeds come from the Supplier's SMS between these times.")
    traffic_to = models.DateTimeField()
    hit = models.OneToOneField("WombleHit", null=True, blank=True, on_delete=models.SET_NULL, related_name="expansion")
    created_at = models.DateTimeField(auto_now_add=True)
    created_by = models.ForeignKey("auth.User", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    created_via = models.CharField(max_length=20, blank=True)
    loaded_at = models.DateTimeField(null=True, blank=True)
    loaded_by = models.ForeignKey("auth.User", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    note = models.CharField(max_length=300, blank=True)
    emailed_at = models.DateTimeField(null=True, blank=True, help_text="When the Client was sent this run's file.")
    emailed_note = models.CharField(max_length=200, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.get_kind_display()} for {self.client} ({self.created_at:%d %b %Y})"


class WombleSeed(TenantOwned):
    run = models.ForeignKey(WombleRun, on_delete=models.CASCADE, related_name="seeds")
    block = models.CharField(max_length=15, db_index=True, help_text="The 100k block: every digit but the last 5.")
    seed = models.CharField(max_length=20, help_text="The busiest number the Supplier sent to in this block.")
    messages = models.PositiveIntegerField(default=0, help_text="SMS the Supplier sent into this block.")
    country = models.ForeignKey("core.Country", null=True, blank=True, on_delete=models.PROTECT)
    network = models.CharField(max_length=80, blank=True)
    sids = models.CharField("Sender IDs", max_length=200, blank=True)
    rate_in = models.DecimalField(max_digits=10, decimal_places=5, null=True, blank=True,
                                  help_text="Money in for this range from the Supplier's rate card, if it has one.")
    content = models.TextField(blank=True, help_text="Distinct message templates, digits masked as #.")
    billing_group = models.ForeignKey("inventory.BillingGroup", null=True, blank=True, on_delete=models.SET_NULL,
                                      related_name="+")

    class Meta:
        ordering = ["-messages", "block"]


class WombleNumber(TenantOwned):
    run = models.ForeignKey(WombleRun, on_delete=models.CASCADE, related_name="numbers")
    seed = models.ForeignKey(WombleSeed, null=True, blank=True, on_delete=models.CASCADE, related_name="numbers")
    number = models.CharField(max_length=20, db_index=True)
    skipped = models.BooleanField(default=False, help_text="Already taken when the run was loaded.")

    class Meta:
        ordering = ["number"]


class WombleHit(TenantOwned):
    """An SMS from the run's Supplier to one of its numbers that the Client took."""

    number = models.ForeignKey(WombleNumber, on_delete=models.CASCADE, related_name="hits")
    message = models.ForeignKey("sms.Message", null=True, on_delete=models.SET_NULL, related_name="+")
    at = models.DateTimeField(db_index=True)
    sender = models.CharField(max_length=32, blank=True)

    class Meta:
        ordering = ["-at"]
        constraints = [models.UniqueConstraint(fields=["message"], name="womble_one_hit_per_message")]
