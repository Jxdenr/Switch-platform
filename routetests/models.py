"""Route tests: one real test SMS or test call through one exact connection, from the portal.

Pressing "Send test SMS" or "Place test call" on a client's connection sends one real message or
call over that connection only (no route plan, no failover), and records exactly what came back:
the real answer code (SMPP, HTTP or SIP), how long it took, the delivery receipt for outbound SMS,
and the call record (CDR) for calls.

Tests are kept apart from traffic: they never appear in SMS records, statements, invoices or stats,
and nobody is charged for them by us (the client may still charge you for a real message or call).
"""
import uuid

from django.conf import settings
from django.db import models
from django.utils import timezone

from core.tenancy import TenantOwned

SMS_OUT, SMS_IN, VOICE = "sms_out", "sms_in", "voice"

KINDS = {
    # kind: (label, what is sent, section that can run it)
    "vendor-bind": ("Outbound SMS client bind (we bind to the client)", SMS_OUT, "wholesale"),
    "client-smsc": ("Client SMSC (we bind to the client's server)", SMS_IN, "customers"),
    "smpp-user": ("Client's SMPP bind to us", SMS_IN, "customers"),
    "http-endpoint": ("Client's HTTP endpoint", SMS_IN, "customers"),
    "termination-ip": ("Client's termination IP (voice)", VOICE, "customers"),
}


class RouteTest(TenantOwned):
    QUEUED, SENT, ANSWERED, DONE, FAILED = "queued", "sent", "answered", "done", "failed"
    STATES = [(QUEUED, "Waiting to send"), (SENT, "Sent, waiting for an answer"),
              (ANSWERED, "Accepted, waiting for the receipt"), (DONE, "Finished"), (FAILED, "Failed")]
    ACTIVE = {QUEUED, SENT, ANSWERED}

    token = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    request_token = models.CharField(max_length=36, null=True, blank=True, unique=True, editable=False,
                                     help_text="The one-time token of the form that sent this test (#325)")
    account = models.ForeignKey("crm.Account", on_delete=models.CASCADE, related_name="route_tests")
    kind = models.CharField(max_length=14, choices=[(k, v[0]) for k, v in KINDS.items()])
    target_id = models.PositiveIntegerField(help_text="The connection tested (its id in its own table)")
    target_label = models.CharField(max_length=200, help_text="The connection as it was when tested")
    destination = models.CharField(max_length=32, help_text="Phone number the SMS or call went to")
    source = models.CharField(max_length=32, blank=True, help_text="Sender ID or caller ID used")
    text = models.CharField(max_length=320, blank=True)
    hold_seconds = models.PositiveSmallIntegerField(default=10, help_text="Calls: how long we stay on once answered")
    requested_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                     related_name="+")
    created_at = models.DateTimeField(default=timezone.now, db_index=True)

    state = models.CharField(max_length=8, choices=STATES, default=QUEUED, db_index=True)
    sent_at = models.DateTimeField(null=True, blank=True)
    answered_at = models.DateTimeField(null=True, blank=True)
    answer_code = models.CharField(max_length=24, blank=True,
                                   help_text="The real answer, e.g. smpp:0x00, http:200, sip:486, net:timeout")
    answer_note = models.CharField(max_length=300, blank=True, help_text="What the answer means here")
    remote_id = models.CharField(max_length=65, blank=True, db_index=True,
                                 help_text="Outbound SMS: the message ID the client gave us")
    remote_id_alt = models.CharField(max_length=65, blank=True, db_index=True)
    # Outbound SMS: the delivery receipt, exactly as the client sent it
    receipt_at = models.DateTimeField(null=True, blank=True)
    receipt_stat = models.CharField(max_length=7, blank=True)
    receipt_err = models.CharField(max_length=10, blank=True)
    network_error = models.CharField(max_length=12, blank=True)
    receipt_raw = models.CharField(max_length=300, blank=True)
    # Calls: the call record (CDR) from the voice switch
    call_uuid = models.CharField(max_length=64, blank=True, db_index=True)
    sip_code = models.PositiveSmallIntegerField(null=True, blank=True)
    hangup_cause = models.CharField(max_length=40, blank=True)
    hangup_cause_q850 = models.PositiveSmallIntegerField(null=True, blank=True)
    pdd_ms = models.PositiveIntegerField(null=True, blank=True)
    duration = models.PositiveIntegerField(null=True, blank=True)
    billsec = models.PositiveIntegerField(null=True, blank=True)
    remote_media_ip = models.CharField(max_length=64, blank=True)
    mos = models.DecimalField(max_digits=4, decimal_places=2, null=True, blank=True)
    cdr_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["kind", "target_id", "state"])]

    def __str__(self):
        return f"Test of {self.target_label} to {self.destination}"

    @property
    def channel(self):
        return KINDS[self.kind][1]

    @property
    def section(self):
        return KINDS[self.kind][2]

    @property
    def kind_label(self):
        return KINDS[self.kind][0]

    @property
    def active(self):
        return self.state in self.ACTIVE

    @property
    def is_call(self):
        return self.channel == VOICE

    def _ms(self, a, b):
        return int((b - a).total_seconds() * 1000) if a and b else None

    @property
    def answer_ms(self):
        """Time from sending to their answer (submit_sm_resp, HTTP reply, or the call being answered)."""
        return self._ms(self.sent_at, self.answered_at)

    @property
    def receipt_ms(self):
        """Outbound SMS: time from sending to the delivery receipt."""
        return self._ms(self.sent_at, self.receipt_at)

    @property
    def receipt_code(self):
        return f"stat:{self.receipt_stat}" if self.receipt_stat else ""

    @property
    def call_code(self):
        """The call's result as a code key: the SIP answer, else the Q.850 cause."""
        if self.sip_code:
            return f"sip:{self.sip_code}"
        if self.hangup_cause_q850 is not None:
            return f"q850:{self.hangup_cause_q850}"
        return ""

    @property
    def hangup_code(self):
        from core.codes import hangup_key
        return hangup_key(self.hangup_cause, self.hangup_cause_q850) if (self.hangup_cause or self.hangup_cause_q850
                                                                          is not None) else ""

    @property
    def tone(self):
        """Pill colour: ok / warn / bad / free."""
        if self.active:
            return "warn"
        if self.state == self.FAILED:
            return "bad"
        if self.channel == SMS_OUT and self.receipt_stat:
            return "ok" if self.receipt_stat == "DELIVRD" else "bad"
        if self.channel == SMS_OUT and not self.receipt_stat:
            return "free"
        return "ok"

    @property
    def outcome(self):
        """Short status for the pill."""
        if self.active:
            return dict(self.STATES)[self.state]
        if self.channel == SMS_OUT:
            if self.state == self.FAILED:
                return "Not accepted"
            return {"DELIVRD": "Delivered"}.get(self.receipt_stat, "Not delivered" if self.receipt_stat
                                                 else "No receipt")
        if self.channel == VOICE:
            return "Answered" if self.billsec or self.answer_code == "sip:200" or (
                self.answered_at and self.state == self.DONE) else "Not answered"
        return "Accepted" if self.state == self.DONE else "Not accepted"

    @property
    def headline(self):
        """One plain sentence on what happened."""
        secs = lambda ms: f"{ms / 1000:.1f} s" if ms is not None else ""  # noqa: E731
        if self.state == self.QUEUED:
            return "Waiting to go out on this connection."
        if self.state == self.SENT:
            return "Calling now…" if self.channel == VOICE else "Sent. Waiting for their answer."
        if self.state == self.ANSWERED:
            return f"The client accepted it in {secs(self.answer_ms)}. Waiting for the delivery receipt."
        if self.channel == SMS_OUT and self.state == self.DONE:
            if self.receipt_stat == "DELIVRD":
                return f"Delivered. Receipt came back {secs(self.receipt_ms)} after sending."
            if self.receipt_stat:
                return f"The client accepted it, but the receipt says {self.receipt_stat}."
            return "The client accepted it, but no delivery receipt came back within 30 minutes."
        if self.channel == VOICE and self.outcome == "Answered":
            held = f", stayed on {self.billsec} s" if self.billsec is not None else ""
            return f"Answered{held}."
        if self.state == self.DONE:
            return f"They accepted it in {secs(self.answer_ms)}."
        return self.answer_note or "It didn't go through."
