"""AI help: chats with the built-in support assistant, and the changes it proposes.

The assistant only reads. When a fix needs a setting changed, it files a ChangeRequest that does
nothing until someone allowed to make that change approves it (see assistant/changes.py)."""
from datetime import timedelta

from django.conf import settings
from django.db import models
from django.utils import timezone

from core.tenancy import TenantOwned

CHANGE_EXPIRY = timedelta(hours=24)


def plan_for(tenant):
    """The AI plan a portal is on: {"label", "model", "prices"} (settings.AI_PLANS)."""
    plans = settings.AI_PLANS
    return plans.get(getattr(tenant, "ai_plan", ""), plans["basic"])


def token_cost(model, input_tokens=0, output_tokens=0, cache_read=0, cache_write=0):
    """US dollars for these tokens at the model's list price. Chats from before plans existed were Opus 5.5."""
    older = settings.AI_PLANS.get(getattr(settings, "AI_OLDER_MODELS", {}).get(model, ""), {}).get("prices")
    p = next((pl["prices"] for pl in settings.AI_PLANS.values() if pl["model"] == model),
             older or settings.AI_PLANS["premium"]["prices"])
    return (input_tokens * p["input"] + output_tokens * p["output"] + cache_read * p["cache_read"]
            + cache_write * p["cache_write"]) / 1_000_000


class AiUsage(TenantOwned):
    """One AI call's tokens, charged to the portal that made it. The monthly AI bill per portal is the
    sum of these (Platform > Portals > portal)."""
    CHAT, IMPORT = "chat", "import"
    at = models.DateTimeField(default=timezone.now, db_index=True)
    kind = models.CharField(max_length=10, choices=[(CHAT, "Ask anything chat"), (IMPORT, "Import column matching")])
    model = models.CharField(max_length=40)
    input_tokens = models.PositiveIntegerField(default=0)
    output_tokens = models.PositiveIntegerField(default=0)
    cache_read_tokens = models.PositiveIntegerField(default=0)
    cache_write_tokens = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["-at"]

    @property
    def cost_usd(self):
        return token_cost(self.model, self.input_tokens, self.output_tokens, self.cache_read_tokens,
                          self.cache_write_tokens)

    @classmethod
    def record(cls, kind, model, usage, tenant=None):
        """Save one call's usage (an API `usage` object or a dict). Never breaks the caller."""
        if not usage:
            return None
        get = (lambda k: usage.get(k) or 0) if isinstance(usage, dict) else (lambda k: getattr(usage, k, 0) or 0)
        kw = {"tenant": tenant} if tenant is not None else {}
        return cls.objects.create(kind=kind, model=model, input_tokens=get("input_tokens"),
                                  output_tokens=get("output_tokens"),
                                  cache_read_tokens=get("cache_read_input_tokens"),
                                  cache_write_tokens=get("cache_creation_input_tokens"), **kw)


def monthly_ai_bill(tenant, months=6):
    """[{month, chats, imports, cost_usd, charge_usd}] newest first, for one portal."""
    from collections import OrderedDict
    from core import tenancy
    now = timezone.localtime()
    starts = []
    y, m = now.year, now.month
    for _ in range(months):
        starts.append((y, m))
        y, m = (y, m - 1) if m > 1 else (y - 1, 12)
    rows = OrderedDict(((y, m), {"month": timezone.datetime(y, m, 1).strftime("%B %Y"), "chats": 0, "imports": 0,
                                 "cost_usd": 0.0}) for y, m in starts)
    first = timezone.make_aware(timezone.datetime(*starts[-1], 1))
    with tenancy.use_tenant(tenant):
        for u in AiUsage.objects.filter(at__gte=first):
            at = timezone.localtime(u.at)
            r = rows.get((at.year, at.month))
            if r is None:
                continue
            r["chats" if u.kind == AiUsage.CHAT else "imports"] += 1
            r["cost_usd"] += u.cost_usd
    markup = 1 + (getattr(tenant, "ai_markup_percent", 0) or 0) / 100
    for r in rows.values():
        r["charge_usd"] = r["cost_usd"] * markup
    return list(rows.values())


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
    # What it's doing right now while thinking ("Checking your binds"), shown under the loading dots.
    step = models.CharField(max_length=60, blank=True)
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
    model = models.CharField(max_length=40, blank=True, help_text="The Claude model that answered (for its price)")
    # Asked from a linked Telegram chat: the answer is sent back there too (assistant/telegram.py).
    telegram_chat = models.CharField(max_length=40, blank=True)

    class Meta:
        ordering = ["-updated_at", "-pk"]

    def __str__(self):
        return self.topic or f"Chat {self.pk}"

    @property
    def cost_usd(self):
        return token_cost(self.model, self.input_tokens, self.output_tokens, self.cache_read_tokens,
                          self.cache_write_tokens)


class ChatMessage(TenantOwned):
    USER, ASSISTANT = "user", "assistant"
    conversation = models.ForeignKey(Conversation, on_delete=models.CASCADE, related_name="messages")
    role = models.CharField(max_length=9, choices=[(USER, "You"), (ASSISTANT, "AI help")])
    text = models.TextField()
    rating = models.SmallIntegerField(null=True, blank=True, help_text="1 helpful, -1 not helpful")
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


class TelegramLink(TenantOwned):
    """One login's own Telegram chat with the portal's bot: ask the AI help questions from the phone, and get a
    morning briefing. Each login links its own chat with a one-time code; nobody shares a chat."""
    HOURS = [(h, f"{h:02d}:00") for h in range(5, 12)]

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="telegram")
    bot = models.ForeignKey("monitor.AlertSettings", null=True, blank=True, on_delete=models.SET_NULL, related_name="+",
                            help_text="Whose bot the chat is with: the portal's own, or the platform's.")
    chat_id = models.CharField(max_length=40, blank=True, db_index=True)
    code = models.CharField(max_length=12, blank=True, db_index=True)
    code_expires = models.DateTimeField(null=True, blank=True)
    linked_at = models.DateTimeField(null=True, blank=True)
    briefing = models.BooleanField(
        "Morning briefing", default=True,
        help_text="A short message each morning: connections down, anything that needs attention, and yesterday's "
                  "money (only if your login can see money).")
    briefing_hour = models.PositiveSmallIntegerField(
        "Send it at", default=8, choices=HOURS, help_text="In your portal's time zone.")
    last_briefing = models.DateField(null=True, blank=True)
    conversation = models.ForeignKey(Conversation, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")

    def __str__(self):
        return f"Telegram for {self.user}"

    @property
    def linked(self):
        return bool(self.chat_id)
