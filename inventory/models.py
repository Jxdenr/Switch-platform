"""Billing groups, numbers and allocations.

Flow, same as the original platform:
1. A supplier gives you a range of numbers -> create a Billing Group for them
   (country, routing type, currency, up to 3 payment terms with a rate in/out).
2. Add the numbers to the group (range + quantity, a pasted list, or a CSV).
3. Allocate numbers to a client, choosing the terms and the client's rate.
   Inbound SMS/calls to an allocated number are routed to that client.
"""
from django.db import models
from django.utils import timezone

from core.tenancy import TenantOwned
from core.validators import NOT_NEGATIVE

SMS, VOICE = "sms", "voice"
CHANNELS = [(SMS, "SMS"), (VOICE, "Voice")]


class BillingGroup(TenantOwned):
    VOICE, SMS, BOTH = "voice", "sms", "both"
    ROUTING_TYPES = [(SMS, "SMS"), (VOICE, "Voice"), (BOTH, "SMS & voice")]

    supplier = models.ForeignKey("crm.Account", on_delete=models.PROTECT, related_name="billing_groups",
                                 limit_choices_to={"is_supplier": True})
    title = models.CharField(max_length=120)
    routing_type = models.CharField("Used for", max_length=5, choices=ROUTING_TYPES, default=SMS,
                                    help_text="Numbers in this group can be used for SMS, voice, or both.")
    number_type = models.ForeignKey("core.NumberType", null=True, blank=True, on_delete=models.PROTECT)
    country = models.ForeignKey("core.Country", on_delete=models.PROTECT)
    network = models.CharField(max_length=60, blank=True)
    currency = models.ForeignKey("core.Currency", on_delete=models.PROTECT)
    blocked = models.BooleanField(default=False)
    active = models.BooleanField(default=True)
    own_use = models.BooleanField(
        "Own use", default=False,
        help_text="Tick for numbers we keep for our own services (our websites, apps, tests). Traffic to them "
                  "still earns Money in from the Supplier, but there is never Money out: no Client is paid. They "
                  "show as \"Own use\" under Our numbers on the Supplier traffic page.")
    note = models.TextField(blank=True)
    # Voice-only settings (kept so voice can be added without a schema change)
    billing_increment_first = models.PositiveIntegerField(default=1)
    billing_increment_next = models.PositiveIntegerField(default=1)
    min_duration = models.PositiveIntegerField(default=0)
    allow_partial_match = models.BooleanField(default=False)
    acd = models.PositiveIntegerField(null=True, blank=True, help_text="Average call duration target (sec)")
    asr = models.PositiveIntegerField(null=True, blank=True, help_text="Answer seizure ratio target (%)")
    max_duration = models.PositiveIntegerField(null=True, blank=True)
    restrict_overlapping = models.BooleanField(default=False)
    concurrent_limit = models.PositiveIntegerField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    last_used = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["country__name", "title"]
        unique_together = [("supplier", "title")]

    def __str__(self):
        return f"{self.title} ({self.supplier})"

    @property
    def channels(self):
        return [SMS, VOICE] if self.routing_type == self.BOTH else [self.routing_type]

    def counts(self):
        total = self.numbers.count()
        allocated = self.numbers.filter(allocations__isnull=False, allocations__ends_at__isnull=True).distinct().count()
        return total, allocated, total - allocated


class BillingGroupRate(TenantOwned):
    """One row per channel, payment-terms slot (1-3) and time-of-day band."""

    billing_group = models.ForeignKey(BillingGroup, on_delete=models.CASCADE, related_name="rates")
    channel = models.CharField(max_length=5, choices=CHANNELS, default=SMS)
    slot = models.PositiveSmallIntegerField(default=1, choices=[(1, "Terms 1"), (2, "Terms 2"), (3, "Terms 3")])
    payment_terms = models.ForeignKey("core.PaymentTerms", on_delete=models.PROTECT)
    time_of_day = models.ForeignKey("core.TimeOfDay", null=True, blank=True, on_delete=models.PROTECT)
    rate_in = models.DecimalField(max_digits=10, decimal_places=5, default=0, validators=NOT_NEGATIVE,
                                  help_text="What the supplier pays us per SMS / minute")
    rate_out = models.DecimalField(max_digits=10, decimal_places=5, default=0, validators=NOT_NEGATIVE,
                                   help_text="Default payout to the client")

    class Meta:
        ordering = ["channel", "slot"]
        unique_together = [("billing_group", "channel", "slot", "time_of_day")]


class Number(TenantOwned):
    number = models.CharField(max_length=20, unique=True, help_text="E.164 digits, no +")
    billing_group = models.ForeignKey(BillingGroup, on_delete=models.PROTECT, related_name="numbers")
    blocked = models.BooleanField(default=False)
    ivr = models.ForeignKey(
        "voice.Ivr", null=True, blank=True, on_delete=models.SET_NULL, related_name="numbers",
        verbose_name="Phone menu",
        help_text="Calls to this number are answered by this menu (IVR) instead of going straight to the Client.")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["number"]

    def __str__(self):
        return "+" + self.number

    @property
    def current_allocation(self):
        return self.allocations.filter(ends_at__isnull=True).select_related("client", "payment_terms").first()

    def active_allocation(self, channel):
        return (self.allocations.filter(ends_at__isnull=True, channel=channel)
                .select_related("client", "payment_terms").first())


class Allocation(TenantOwned):
    """A number given to a client for one channel. History is kept: unallocating sets ends_at.
    A number in an "SMS & voice" group can have one active SMS allocation and one active voice
    allocation (normally to the same client)."""

    number = models.ForeignKey(Number, on_delete=models.CASCADE, related_name="allocations")
    channel = models.CharField(max_length=5, choices=CHANNELS, default=SMS)
    client = models.ForeignKey("crm.Account", on_delete=models.PROTECT, related_name="allocations",
                               limit_choices_to={"is_client": True})
    payment_terms = models.ForeignKey("core.PaymentTerms", null=True, blank=True, on_delete=models.PROTECT)
    all_terms = models.BooleanField(default=False)
    service = models.CharField(max_length=30, blank=True, help_text="Voice service (Route, Playback...). Blank for SMS.")
    trunk = models.CharField(max_length=48, blank=True, default="")
    min_duration = models.PositiveIntegerField(null=True, blank=True)
    max_duration = models.PositiveIntegerField(null=True, blank=True)
    starts_at = models.DateTimeField(default=timezone.now)
    ends_at = models.DateTimeField(null=True, blank=True, db_index=True)

    class Meta:
        ordering = ["-starts_at"]
        constraints = [
            models.UniqueConstraint(fields=["number", "channel"], condition=models.Q(ends_at__isnull=True),
                                    name="one_active_allocation_per_number_channel"),
        ]

    def __str__(self):
        return f"{self.number} -> {self.client} ({self.channel})"


class AllocationRate(TenantOwned):
    """The client's payout for this allocation, per terms slot and time band."""

    allocation = models.ForeignKey(Allocation, on_delete=models.CASCADE, related_name="rates")
    slot = models.PositiveSmallIntegerField(default=1)
    payment_terms = models.ForeignKey("core.PaymentTerms", null=True, blank=True, on_delete=models.PROTECT)
    time_of_day = models.ForeignKey("core.TimeOfDay", null=True, blank=True, on_delete=models.PROTECT)
    rate_out = models.DecimalField(max_digits=10, decimal_places=5, validators=NOT_NEGATIVE)


class RateCard(TenantOwned):
    """One version of the SMS price list agreed with one Supplier (Money in: what they pay us per SMS to our
    numbers) or one Client (Money out: what we pay them). Prices are per country, or one network in it.

    Every account can have one. A draft is edited (by hand or from an uploaded file) and published with the
    date it starts; every published version is kept, so you can see what was agreed when and export it to
    send to the carrier. The version in use at a moment is the latest published one whose date has come.

    A billing group's own rate is more exact, so it wins; the card is the price for numbers whose group has
    no rate, and for countries where the Supplier sends us their full stream before we hold any numbers."""

    MONEY_IN, MONEY_OUT = "in", "out"
    SIDES = [(MONEY_IN, "Money in (the Supplier pays us)"), (MONEY_OUT, "Money out (we pay the Client)")]
    DRAFT, PUBLISHED, CANCELLED = "draft", "published", "cancelled"
    STATUSES = [(DRAFT, "Draft"), (PUBLISHED, "Published"), (CANCELLED, "Cancelled")]

    account = models.ForeignKey("crm.Account", on_delete=models.CASCADE, related_name="rate_cards")
    side = models.CharField(max_length=3, choices=SIDES)
    SMS, VOICE = "sms", "voice"
    CHANNELS = [(SMS, "SMS (price per message)"), (VOICE, "Calls (price per minute)")]
    channel = models.CharField(max_length=5, default=SMS, choices=CHANNELS)
    version = models.PositiveIntegerField(null=True, blank=True, help_text="1, 2, 3... given when published.")
    status = models.CharField(max_length=10, choices=STATUSES, default=DRAFT, db_index=True)
    effective_from = models.DateTimeField(null=True, blank=True, db_index=True,
                                          help_text="When these prices start. SMS before it keep the old ones.")
    currency = models.CharField(max_length=3, blank=True)
    note = models.CharField(max_length=300, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    created_by = models.ForeignKey("auth.User", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    published_at = models.DateTimeField(null=True, blank=True)
    sent_at = models.DateTimeField(null=True, blank=True, help_text="When it was last downloaded to send.")
    confirmed_at = models.DateTimeField(null=True, blank=True)
    confirmed_note = models.CharField(max_length=200, blank=True,
                                      help_text="Who confirmed it and how, e.g. 'Oksana by email'.")

    class Meta:
        ordering = ["-version", "-created_at"]
        constraints = [models.UniqueConstraint(fields=["account", "side", "channel", "version"],
                                               name="one_rate_card_version")]

    def __str__(self):
        return f"{self.account} {self.side_word} v{self.version or ' draft'}"

    @property
    def side_word(self):
        return "Money in" if self.side == self.MONEY_IN else "Money out"


class RateCardLine(TenantOwned):
    """One price on a rate card: a whole country, or one network in it. `change` compares it with the version
    before. A removed line keeps its old price in previous_rate and has no rate."""

    NEW, INCREASE, DECREASE, SAME, REMOVED = "new", "increase", "decrease", "same", "removed"
    CHANGES = [(NEW, "New"), (INCREASE, "Increase"), (DECREASE, "Decrease"), (SAME, "Unchanged"),
               (REMOVED, "Removed")]

    card = models.ForeignKey(RateCard, on_delete=models.CASCADE, related_name="lines")
    country = models.ForeignKey("core.Country", on_delete=models.CASCADE, related_name="+")
    network = models.ForeignKey("wholesale.Network", null=True, blank=True, on_delete=models.CASCADE, related_name="+")
    rate = models.DecimalField(max_digits=10, decimal_places=5, null=True, blank=True)
    previous_rate = models.DecimalField(max_digits=10, decimal_places=5, null=True, blank=True)
    change = models.CharField(max_length=8, choices=CHANGES, default=SAME)
    full_stream = models.BooleanField(
        default=False, help_text="They send us the whole country's traffic: we take what lands on our numbers "
                                 "and send the rest back with their send-back code.")

    class Meta:
        ordering = ["country__name", "network__name"]
        # One line per country/network on a card: kept by the code that writes lines (a blank network
        # can't be covered by a plain unique constraint on every database).

    def __str__(self):
        return f"{self.network or self.country}: {self.rate}"
