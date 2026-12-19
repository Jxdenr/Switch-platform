"""Inbound SMS records, client forwarding and blocking rules."""
import uuid

from django.db import models

from core.tenancy import TenantOwned


class Message(TenantOwned):
    RECEIVED, FORWARDED, FAILED, NO_ROUTE, BLOCKED = "received", "forwarded", "failed", "no_route", "blocked"
    STATUSES = [(RECEIVED, "Received"), (FORWARDED, "Forwarded"), (FAILED, "Forward failed"),
                (NO_ROUTE, "No route"), (BLOCKED, "Blocked")]

    uuid = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    jasmin_replay_key = models.CharField(max_length=64, null=True, blank=True, editable=False)
    received_at = models.DateTimeField(db_index=True)
    supplier = models.ForeignKey("crm.Account", null=True, on_delete=models.SET_NULL, related_name="+")
    smpp_user = models.ForeignKey("crm.SmppUser", null=True, blank=True, on_delete=models.SET_NULL)
    smsc = models.ForeignKey("crm.Smsc", null=True, blank=True, on_delete=models.SET_NULL)
    http_user = models.ForeignKey("crm.HttpUser", null=True, blank=True, on_delete=models.SET_NULL,
                                  help_text="Supplier sent it to us over HTTP")
    client = models.ForeignKey("crm.Account", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    http_endpoint = models.ForeignKey("crm.HttpEndpoint", null=True, blank=True, on_delete=models.SET_NULL)
    client_bind = models.ForeignKey("crm.SmppUser", null=True, blank=True, on_delete=models.SET_NULL,
                                    related_name="delivered_messages",
                                    help_text="Client receives it over SMPP on this bind")
    client_smsc = models.ForeignKey("crm.ClientSmsc", null=True, blank=True, on_delete=models.SET_NULL,
                                    related_name="delivered_messages",
                                    help_text="We send it to the client's own SMPP server over this bind")
    number = models.ForeignKey("inventory.Number", null=True, blank=True, on_delete=models.SET_NULL)
    billing_group = models.ForeignKey("inventory.BillingGroup", null=True, blank=True, on_delete=models.SET_NULL)
    source = models.CharField(max_length=32, db_index=True)
    destination = models.CharField(max_length=32, db_index=True)
    source_ton = models.PositiveSmallIntegerField(null=True, blank=True)
    source_npi = models.PositiveSmallIntegerField(null=True, blank=True)
    dest_ton = models.PositiveSmallIntegerField(null=True, blank=True)
    dest_npi = models.PositiveSmallIntegerField(null=True, blank=True)
    registered_delivery = models.BooleanField(default=False)
    # Long SMS sent in parts (UDH or sar_ TLVs). Each part is its own record (Suppliers bill per part); the
    # Client gets the whole text once, on part 1, when every part is in (sms/parts.py).
    part_key = models.CharField(max_length=120, blank=True, db_index=True,
                                help_text="Same for every part of one long SMS: supplier, sender, number, reference")
    part_num = models.PositiveSmallIntegerField(null=True, blank=True)
    part_total = models.PositiveSmallIntegerField(null=True, blank=True)
    waiting_parts = models.BooleanField(default=False, db_index=True,
                                        help_text="Held until the other parts arrive (or the wait runs out)")
    # Delivery receipt back to the Supplier (only if they asked and their account says so, sms/receipts.py).
    RECEIPT_STATES = [("", "None"), ("sending", "Sending"), ("sent", "Sent"), ("failed", "Failed")]
    receipt_state = models.CharField(max_length=7, blank=True, choices=RECEIPT_STATES)
    receipt_claimed_at = models.DateTimeField(null=True, blank=True)
    receipt_attempts = models.PositiveSmallIntegerField(default=0)
    joined_into = models.ForeignKey("self", null=True, blank=True, on_delete=models.SET_NULL,
                                    related_name="joined_parts",
                                    help_text="This part was passed on inside that record's full text")
    body = models.TextField(blank=True)
    status = models.CharField(max_length=10, choices=STATUSES, default=RECEIVED, db_index=True)
    forward_attempts = models.PositiveSmallIntegerField(default=0)
    forwarded_at = models.DateTimeField(null=True, blank=True)
    last_attempt_at = models.DateTimeField(null=True, blank=True)
    last_error = models.CharField(max_length=300, blank=True)
    client_code = models.CharField(max_length=24, blank=True, db_index=True,
                                   help_text="The client's answer on the last delivery try, e.g. http:503 or "
                                             "smpp:0x58 (see core/codes.py)")
    supplier_code = models.CharField(max_length=24, blank=True, db_index=True,
                                     help_text="What we answered the supplier when it arrived, e.g. smpp:0x00 "
                                               "(accepted) or smpp:0x0B (number not ours). See core/codes.py")
    block_rule = models.ForeignKey("BlockRule", null=True, blank=True, on_delete=models.SET_NULL, related_name="hits")
    # Rates are copied in when the message arrives so later rate changes never rewrite history.
    currency = models.CharField(max_length=3, blank=True)
    payment_terms = models.CharField(max_length=30, blank=True)
    rate_in = models.DecimalField(max_digits=10, decimal_places=5, default=0)
    rate_out = models.DecimalField(max_digits=10, decimal_places=5, default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["tenant", "jasmin_replay_key"],
                                    condition=models.Q(jasmin_replay_key__isnull=False),
                                    name="sms_jasmin_replay_unique"),
        ]
        ordering = ["-received_at"]
        indexes = [models.Index(fields=["client", "received_at"]), models.Index(fields=["supplier", "received_at"]),
                   models.Index(fields=["smpp_user", "registered_delivery", "receipt_state", "received_at"],
                                name="sms_receipts_due")]

    def __str__(self):
        return f"{self.source} -> {self.destination}"

    @property
    def status_code(self):
        """The real code that best describes where this SMS ended up: the client's answer once we tried
        to deliver it, otherwise what we told the supplier."""
        if self.status in (self.FORWARDED, self.FAILED) and self.client_code:
            return self.client_code
        return self.supplier_code

    # The simple outcome shown in the Status column. The real code stays beside it (status_code).
    ACCEPTED, REJECTED, ROUTED = "accepted", "rejected", "routed"
    OUTCOMES = [(ACCEPTED, "Accepted"), (REJECTED, "Rejected"), (ROUTED, "Routed")]
    OUTCOME_TIPS = {
        ACCEPTED: "We took this SMS from the Supplier but it has not been passed on to a Client (yet).",
        REJECTED: "We refused this SMS, or a block rule stopped it. It was not passed on.",
        ROUTED: "We took this SMS from the Supplier and passed it on to a Client.",
    }
    OK_SUPPLIER_CODES = ("smpp:0x00", "http:200")  # what we answer a Supplier when we take an SMS

    @property
    def outcome(self):
        if self.status == self.FORWARDED:
            return self.ROUTED
        if self.status == self.BLOCKED or (self.supplier_code and self.supplier_code not in self.OK_SUPPLIER_CODES):
            return self.REJECTED
        return self.ACCEPTED

    def get_outcome_display(self):
        return dict(self.OUTCOMES)[self.outcome]

    @classmethod
    def outcome_q(cls, outcome):
        """A filter for one outcome, matching the `outcome` property above."""
        from django.db.models import Q
        routed = Q(status=cls.FORWARDED)
        rejected = ~routed & (Q(status=cls.BLOCKED) | (~Q(supplier_code="") & ~Q(supplier_code__in=cls.OK_SUPPLIER_CODES)))
        return {cls.ROUTED: routed, cls.REJECTED: rejected, cls.ACCEPTED: ~routed & ~rejected}.get(outcome)

    @property
    def received_via(self):
        if self.http_user_id:
            return "HTTP"
        return "SMPP" if (self.smpp_user_id or self.smsc_id) else ""

    @property
    def delivered_via(self):
        return "HTTP" if self.http_endpoint_id else ("SMPP" if (self.client_bind_id or self.client_smsc_id) else "")


class BlockRule(TenantOwned):
    """Replaces Restrictions, SMS Restrictions and Black List on the old platform.

    A rule applies to everyone, to one supplier's traffic, to one client's traffic, or to one
    billing group. Most rules block (number, prefix, sender ID); a limit rule caps how many SMS
    one destination number may receive per hour, which catches SMS pumping early."""

    NUMBER, PREFIX, SENDER, LIMIT, CONTENT = "number", "prefix", "sender", "limit", "content"
    TYPES = [(SENDER, "Block a sender ID"), (PREFIX, "Block a number prefix"), (NUMBER, "Block one number"),
             (LIMIT, "Limit SMS per number per hour"), (CONTENT, "Block text containing")]
    ALL, SUPPLIER, CLIENT, GROUP, CUSTOMER = "all", "supplier", "client", "group", "customer"
    SCOPES = [(ALL, "Everyone"), (SUPPLIER, "A supplier"), (CLIENT, "A client"), (GROUP, "A billing group"),
              (CUSTOMER, "A wholesale customer")]

    rule_type = models.CharField(max_length=7, choices=TYPES)
    value = models.CharField(max_length=80)
    scope = models.CharField("Applies to", max_length=8, choices=SCOPES, default=ALL)
    account = models.ForeignKey("crm.Account", null=True, blank=True, on_delete=models.CASCADE,
                                help_text="The supplier or client this rule applies to")
    billing_group = models.ForeignKey("inventory.BillingGroup", null=True, blank=True, on_delete=models.CASCADE,
                                      related_name="block_rules")
    reason = models.CharField(max_length=200, blank=True)
    paused = models.BooleanField(default=False, help_text="Paused rules are kept but block nothing.")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["scope", "rule_type", "value"]

    def __str__(self):
        if self.rule_type == self.LIMIT:
            return f"Max {self.value} SMS per number per hour"
        return f"{self.get_rule_type_display()}: {self.value}"

    @property
    def target(self):
        if self.scope == self.GROUP:
            return self.billing_group
        if self.scope in (self.SUPPLIER, self.CLIENT, self.CUSTOMER):
            return self.account
        return None

    def target_label(self):
        t = self.target
        return f"{self.get_scope_display()[2:].capitalize()}: {t}" if t else "Everyone"

    @classmethod
    def applying(cls, supplier=None, client=None, billing_group=None, customer=None):
        q = models.Q(scope=cls.ALL)
        if customer:
            q |= models.Q(scope=cls.CUSTOMER, account=customer)
        if supplier:
            q |= models.Q(scope=cls.SUPPLIER, account=supplier)
        if client:
            q |= models.Q(scope=cls.CLIENT, account=client)
        if billing_group:
            q |= models.Q(scope=cls.GROUP, billing_group=billing_group)
        return cls.objects.filter(q, paused=False)

    def matches(self, source, destination, body=""):
        """Number, prefix, sender and content rules. Limit rules are counted by the caller."""
        if self.rule_type == self.NUMBER:
            return destination == self.value
        if self.rule_type == self.PREFIX:
            return destination.startswith(self.value)
        if self.rule_type == self.SENDER:
            return source.lower() == self.value.lower()
        if self.rule_type == self.CONTENT:
            return bool(self.value) and self.value.lower() in (body or "").lower()
        return False

    @classmethod
    def blocks(cls, source, destination, client=None, supplier=None, billing_group=None, at=None, body=""):
        for r in cls.applying(supplier, client, billing_group):
            if r.matches(source, destination, body):
                return r
            if r.rule_type == cls.LIMIT and r.value.isdigit():
                from datetime import timedelta
                from django.utils import timezone
                at = at or timezone.now()
                recent = Message.objects.filter(destination=destination, received_at__gt=at - timedelta(hours=1),
                                                received_at__lte=at).exclude(status=Message.BLOCKED).count()
                if recent >= int(r.value):
                    return r
        return None


class SentBack(TenantOwned):
    """How much traffic we sent back to a supplier, per day, country, way and code.

    Numbers that aren't ours are refused (a supplier sending us a whole country's traffic re-routes
    them). They aren't stored one by one unless the supplier's "Keep a record" setting is on: only these
    counts are kept, so the records hold real messages and a busy stream costs no write per refusal.
    See sms/refusals.py."""
    SMS, VOICE = "sms", "voice"
    day = models.DateField(db_index=True, help_text="UTC day")
    supplier = models.ForeignKey("crm.Account", on_delete=models.CASCADE, related_name="+")
    country = models.CharField(max_length=2, blank=True, help_text="ISO code of the number's country, blank if unknown")
    channel = models.CharField(max_length=5, choices=[(SMS, "SMS"), (VOICE, "Calls")])
    code = models.CharField(max_length=24, help_text="What we answered, e.g. smpp:0x0B or sip:503")
    count = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["-day"]
        constraints = [models.UniqueConstraint(fields=["tenant", "day", "supplier", "country", "channel", "code"],
                                               name="sent_back_one_row")]
