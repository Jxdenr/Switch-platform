"""AI help: chats with the built-in support assistant, and the changes it proposes.

The assistant only reads. When a fix needs a setting changed, it files a ChangeRequest that does
nothing until someone allowed to make that change approves it (see assistant/changes.py)."""
from datetime import timedelta

from django.conf import settings
from django.db import models
from django.utils import timezone

from core.tenancy import TenantOwned

CHANGE_EXPIRY = timedelta(hours=24)


class Conversation(TenantOwned):
    READY, THINKING, FAILED = "ready", "thinking", "failed"
    STATUSES = [(READY, "Answered"), (THINKING, "Thinking"), (FAILED, "Failed")]

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    # Client-portal logins: the one account they're limited to, kept for the record.
    account = models.ForeignKey("crm.Account", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    topic = models.CharField(max_length=120, blank=True)
    page = models.CharField(max_length=200, blank=True, help_text="The page they asked from")
    started_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(default=timezone.now)
    status = models.CharField(max_length=8, choices=STATUSES, default=READY, db_index=True)
    error = models.CharField(max_length=300, blank=True)
    # The conversation exactly as sent to the model (content blocks), so it can be continued.
    history = models.JSONField(default=list, blank=True)
    rating = models.SmallIntegerField(null=True, blank=True, help_text="1 helpful, -1 not helpful")
    escalated_at = models.DateTimeField(null=True, blank=True, db_index=True)
    escalation_note = models.TextField(blank=True)
    handled_at = models.DateTimeField(null=True, blank=True)
    handled_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name="+")
    input_tokens = models.PositiveIntegerField(default=0)
    output_tokens = models.PositiveIntegerField(default=0)
    cache_read_tokens = models.PositiveIntegerField(default=0)
    cache_write_tokens = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["-updated_at", "-pk"]

    def __str__(self):
        return self.topic or f"Chat {self.pk}"

    @property
    def cost_usd(self):
        p = settings.ASSISTANT_PRICES
        return (self.input_tokens * p["input"] + self.output_tokens * p["output"]
                + self.cache_read_tokens * p["cache_read"] + self.cache_write_tokens * p["cache_write"]) / 1_000_000


class ChatMessage(TenantOwned):
    USER, ASSISTANT = "user", "assistant"
    conversation = models.ForeignKey(Conversation, on_delete=models.CASCADE, related_name="messages")
    role = models.CharField(max_length=9, choices=[(USER, "You"), (ASSISTANT, "AI help")])
    text = models.TextField()
    at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["at", "pk"]


class ChangeRequest(TenantOwned):
    PENDING, APPLIED, DECLINED, EXPIRED, STALE, FAILED, UNDONE = (
        "pending", "applied", "declined", "expired", "stale", "failed", "undone")
    STATUSES = [(PENDING, "Waiting for approval"), (APPLIED, "Approved and done"), (DECLINED, "Declined"),
                (EXPIRED, "Expired"), (STALE, "Out of date"), (FAILED, "Failed"), (UNDONE, "Undone")]

    conversation = models.ForeignKey(Conversation, null=True, blank=True, on_delete=models.SET_NULL,
                                     related_name="changes")
    requested_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    kind = models.CharField(max_length=30)
    params = models.JSONField(default=dict)
    before = models.JSONField(default=dict, help_text="The settings as they were when proposed")
    summary = models.CharField(max_length=300, help_text="What will change, in plain words")
    reason = models.TextField(blank=True, help_text="Why the assistant thinks this fixes the problem")
    status = models.CharField(max_length=8, choices=STATUSES, default=PENDING, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    expires_at = models.DateTimeField()
    decided_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name="+")
    decided_at = models.DateTimeField(null=True, blank=True)
    result = models.CharField(max_length=300, blank=True)

    class Meta:
        ordering = ["-created_at", "-pk"]

    def __str__(self):
        return self.summary

    def save(self, *args, **kwargs):
        if not self.expires_at:
            self.expires_at = timezone.now() + CHANGE_EXPIRY
        super().save(*args, **kwargs)

    @property
    def is_open(self):
        return self.status == self.PENDING and self.expires_at > timezone.now()

    def expire_if_due(self):
        if self.status == self.PENDING and self.expires_at <= timezone.now():
            ChangeRequest.objects.filter(pk=self.pk, status=self.PENDING).update(status=self.EXPIRED)
            self.status = self.EXPIRED
        return self
