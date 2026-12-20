from functools import wraps

from django import forms
from django.conf import settings
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from core.access import can_edit, client_account, is_owner, is_platform_admin, is_team, role

from . import changes as ch
from . import engine
from core.models import log
from .models import ChangeRequest, ChatMessage, Conversation, TelegramLink

TOPICS = [
    ("bind", "My bind is down", "My bind is down. Can you check what's wrong and whose side it's on?"),
    ("message", "Where is my message?", "I'm looking for a message. Number (or message ID) and roughly when: "),
    ("blocked", "Why was it blocked or not sent?", "A message was blocked or not sent. Number and roughly when: "),
    ("numbers", "My numbers aren't getting SMS", "My number isn't receiving SMS. The number is: "),
    ("bill", "Question about my bill", "I have a question about my statement for last month: "),
    ("howto", "How do I...?", "How do I "),
]


def ai_user(view):
    """Any portal login (owner, team member or client) in a portal with AI help switched on."""
    @wraps(view)
    def wrapper(request, *a, **kw):
        if is_platform_admin(request.user):
            return redirect("platform")
        if role(request.user) is None:
            raise PermissionDenied
        t = getattr(request, "tenant", None)
        if not (t and t.assistant_enabled):
            return render(request, "assistant/off.html", {"nav": "assistant", "reason": "portal"}, status=403)
        return view(request, *a, **kw)
    return wrapper


def inbox_user(user):
    """Who handles support in a portal: owners and team members who can change things."""
    return is_team(user) and can_edit(user)


def _own(request, pk):
    return get_object_or_404(Conversation, pk=pk, user=request.user)


@ai_user
def home(request):
    conv = None
    if request.GET.get("c"):
        conv = _own(request, request.GET["c"])
    topic = next((t for t in TOPICS if t[0] == request.GET.get("topic")), None)
    recent = Conversation.objects.filter(user=request.user)[:10]
    return render(request, "assistant/home.html", {
        "nav": "assistant", "conv": conv, "chat": conv.messages.all() if conv else [],
        "changes": conv.changes.all() if conv else [], "imports": conv.imports.all() if conv else [],
        "topics": TOPICS, "recent": recent,
        "draft": topic[2] if topic else "", "came_from": request.GET.get("from", "")[:200],
        "configured": engine.configured(),
        "at_limit": conv is not None and conv.messages.filter(role=ChatMessage.USER).count() >= settings.ASSISTANT_MAX_MESSAGES})


def _chats_today(tenant):
    start = timezone.localtime().replace(hour=0, minute=0, second=0, microsecond=0)
    return Conversation.objects.filter(started_at__gte=start).count()


def _wants_json(request):
    return "application/json" in request.headers.get("Accept", "")


@ai_user
@require_POST
def send(request):
    text = (request.POST.get("text") or "").strip()[:4000]
    conv = _own(request, request.POST["c"]) if request.POST.get("c") else None
    back = f"/help/?c={conv.pk}" if conv else "/help/"
    as_json = _wants_json(request)

    def refuse(level, msg, to=back):
        if as_json:
            return JsonResponse({"ok": False, "error": msg, "c": conv.pk if conv else None})
        level(request, msg)
        return redirect(to)

    if not text:
        return refuse(messages.error, "Type your question first.")
    if not engine.configured():
        return refuse(messages.error, "AI help isn't set up on this server yet (no Anthropic API key). Ask the "
                                      "platform admin.")
    if conv and conv.status == Conversation.THINKING:
        return refuse(messages.info, "Still working on your last question. This page refreshes by itself.")
    if conv and conv.messages.filter(role=ChatMessage.USER).count() >= settings.ASSISTANT_MAX_MESSAGES:
        return refuse(messages.error, "This chat is long enough. Start a new one, or press Send to support.")
    if not conv:
        if _chats_today(request.tenant) >= request.tenant.assistant_daily_limit:
            return refuse(messages.error, "Your portal has used today's AI help chats. Send your question to "
                                          "support instead, or try again tomorrow.", "/help/")
        conv = Conversation.objects.create(user=request.user, account=client_account(request.user),
                                           topic=text[:120], page=request.POST.get("from", "")[:200])
    ChatMessage.objects.create(conversation=conv, role=ChatMessage.USER, text=text)
    conv.history = list(conv.history) + [{"role": "user", "content": text}]
    conv.status, conv.updated_at = Conversation.THINKING, timezone.now()
    conv.save()
    if as_json:
        return JsonResponse({"ok": True, "c": conv.pk})
    return redirect(f"/help/?c={conv.pk}")


def _sees_money(user):
    from core.access import can
    return is_team(user) and can(user, "money")


def _drafts(conv, user):
    """Changes and imports prepared in this chat, with what the person may do with each."""
    out = []
    for c in conv.changes.all():
        c.expire_if_due()
        may = c.status == ChangeRequest.PENDING and ch.may_approve(user, c)
        out.append({"type": "change", "id": c.pk, "summary": c.summary, "status": c.get_status_display(),
                    "pending": c.status == ChangeRequest.PENDING, "may": may, "url": f"/help/changes/{c.pk}/",
                    "result": c.result, "money": c.params.get("money") if _sees_money(user) else None})
    from imports.models import ImportBatch
    for b in conv.imports.all().order_by("created_at"):
        r = b.report or {}
        parts = [f"{k['label']}: {k['new']} new, {k['updated']} updated" for k in r.get("kinds", [])]
        out.append({"type": "import", "id": b.pk, "summary": "Set up in bulk: " + ("; ".join(parts) or b.filename),
                    "status": b.get_status_display(), "pending": b.status == ImportBatch.CHECKED,
                    "may": b.status == ImportBatch.CHECKED and is_owner(user) and b.created_by_id == user.pk,
                    "problems": r.get("problem_total", 0), "url": f"/import/{b.pk}/"})
    return out


@ai_user
def live(request, pk):
    """The chat as JSON, for the Ask anything box: polled while an answer is on its way."""
    from .templatetags.chat import chat_text
    conv = _own(request, pk)
    return JsonResponse({
        "c": conv.pk, "status": conv.status, "step": conv.step if conv.status == Conversation.THINKING else "", "full": f"/help/?c={conv.pk}",
        "messages": [{"id": m.pk, "role": m.role, "rating": m.rating,
                      "who": settings.ASSISTANT_NAME if m.role == ChatMessage.ASSISTANT else m.get_role_display(),
                      "at": timezone.localtime(m.at).strftime("%H:%M"), "html": str(chat_text(m.text))}
                     for m in conv.messages.all()],
        "drafts": _drafts(conv, request.user),
        "at_limit": conv.messages.filter(role=ChatMessage.USER).count() >= settings.ASSISTANT_MAX_MESSAGES})


@ai_user
@require_POST
def import_draft(request, pk):
    """Confirm or Cancel a bulk set-up prepared in the chat. Only the owner who asked for it."""
    from connector import tools as ct
    from imports.models import ImportBatch
    b = get_object_or_404(ImportBatch, pk=pk, conversation__isnull=False, created_by=request.user)
    if not is_owner(request.user):
        raise PermissionDenied
    conv, action = b.conversation, request.POST.get("action")
    try:
        if action == "confirm":
            r = ct.run_import(b, request.user, via="assistant")
            msg = f"Done: set up {r['good']:,} rows." + (f" {r['problem_total']:,} rows with problems were left "
                                                         f"out (see /import/{b.pk}/)." if r["problem_total"] else "")
        elif action == "cancel":
            ct.cancel_import(b, request.user, via="assistant")
            msg = "Cancelled: nothing was set up."
        else:
            raise Http404
        ok = True
    except ct.ToolError as e:
        ok, msg = False, str(e)
    if ok:
        ChatMessage.objects.create(conversation=conv, role=ChatMessage.ASSISTANT,
                                   text=f"Update: {msg} ({request.user.get_full_name() or request.user.email})")
    if _wants_json(request):
        return JsonResponse({"ok": ok, "message": msg})
    (messages.success if ok else messages.error)(request, msg)
    return redirect(f"/help/?c={conv.pk}")


@ai_user
@require_POST
def rate_message(request, pk, message_id):
    """Rate a completed answer in the signed-in person's own conversation."""
    conv = _own(request, pk)
    message = get_object_or_404(conv.messages, pk=message_id, role=ChatMessage.ASSISTANT)
    rating = request.POST.get("rating")
    if rating not in ("good", "bad"):
        return JsonResponse({"ok": False, "message": "Choose helpful or not helpful."}, status=400)
    if conv.status != Conversation.READY:
        return JsonResponse({"ok": False, "message": "Wait for the answer to finish."}, status=409)
    message.rating = 1 if rating == "good" else -1
    message.save(update_fields=["rating"])
    return JsonResponse({"ok": True, "rating": message.rating})


@ai_user
@require_POST
def rate(request, pk):
    conv = _own(request, pk)
    conv.rating = 1 if request.POST.get("rating") == "good" else -1
    conv.save(update_fields=["rating"])
    messages.success(request, "Thanks. Your team uses this to check how AI help is doing.")
    return redirect(f"/help/?c={conv.pk}")


@ai_user
@require_POST
def escalate(request, pk):
    from emails.sender import send as send_email
    from monitor.notify import owner_emails
    conv = _own(request, pk)
    if conv.escalated_at:
        messages.info(request, "Already sent to support.")
        return redirect(f"/help/?c={conv.pk}")
    conv.escalated_at = timezone.now()
    conv.escalation_note = (request.POST.get("note") or "").strip()[:2000]
    conv.handled_at = None
    conv.save(update_fields=["escalated_at", "escalation_note", "handled_at"])
    who = request.user.get_full_name() or request.user.email
    site = getattr(settings, "SITE_URL", "").rstrip("/")
    transcript = "\n\n".join(f"{m.get_role_display()}: {m.text}" for m in conv.messages.all())
    send_email("other", f"Support request from {who}: {conv.topic}"[:200], owner_emails(request.tenant),
               f"{who} pressed Send to support in AI help.\n\nTheir note: {conv.escalation_note or '(none)'}\n\n"
               f"Open it: {site}/help/chats/{conv.pk}/\n\n--- The chat ---\n\n{transcript}",
               tenant=request.tenant, reply_to=[request.user.email] if request.user.email else None)
    messages.success(request, "Sent to your support team with the whole chat. They'll get back to you.")
    return redirect(f"/help/?c={conv.pk}")


@ai_user
def inbox(request):
    if not inbox_user(request.user):
        raise PermissionDenied
    open_chats = Conversation.objects.filter(escalated_at__isnull=False, handled_at__isnull=True).select_related("user")
    pending = [c.expire_if_due() for c in ChangeRequest.objects.filter(status=ChangeRequest.PENDING)
               .select_related("requested_by")]
    pending = [c for c in pending if c.status == ChangeRequest.PENDING and ch.may_approve(request.user, c)]
    recent_changes = ChangeRequest.objects.exclude(status=ChangeRequest.PENDING).select_related(
        "requested_by", "decided_by")[:20]
    all_chats = Conversation.objects.select_related("user")[:30] if is_owner(request.user) else []
    return render(request, "assistant/inbox.html", {
        "nav": "assistant_inbox", "open_chats": open_chats, "pending": pending, "recent_changes": recent_changes,
        "all_chats": all_chats, "today": _chats_today(request.tenant), "limit": request.tenant.assistant_daily_limit})


@ai_user
def chat_detail(request, pk):
    """A chat as the support team sees it (read-only)."""
    conv = get_object_or_404(Conversation.objects.select_related("user"), pk=pk)
    if conv.user_id != request.user.pk and not (inbox_user(request.user)
                                                and (conv.escalated_at or is_owner(request.user))):
        raise Http404
    if request.method == "POST" and inbox_user(request.user):
        conv.handled_at, conv.handled_by = timezone.now(), request.user
        conv.save(update_fields=["handled_at", "handled_by"])
        messages.success(request, "Marked as handled.")
        return redirect("assistant_inbox")
    return render(request, "assistant/chat_detail.html", {
        "nav": "assistant_inbox", "conv": conv, "chat": conv.messages.all(), "changes": conv.changes.all(),
        "can_handle": inbox_user(request.user) and conv.escalated_at and not conv.handled_at})


@ai_user
def change_detail(request, pk):
    c = get_object_or_404(ChangeRequest.objects.select_related("requested_by", "decided_by", "conversation"), pk=pk)
    c.expire_if_due()
    may = ch.may_approve(request.user, c)
    if c.requested_by_id != request.user.pk and not may:
        raise Http404
    if request.method == "POST":
        if not may:
            raise PermissionDenied
        action = request.POST.get("action")
        fn = {"approve": ch.approve, "decline": ch.decline, "undo": ch.undo}.get(action)
        if not fn:
            raise Http404
        ok, msg = fn(c, request.user)
        (messages.success if ok else messages.error)(request, msg)
        if c.conversation_id and ok:
            ChatMessage.objects.create(conversation_id=c.conversation_id, role=ChatMessage.ASSISTANT,
                                       text=f"Update: {msg} ({request.user.get_full_name() or request.user.email})")
        if _wants_json(request):
            return JsonResponse({"ok": ok, "message": msg})
        return redirect("assistant_change", pk=c.pk)
    return render(request, "assistant/change.html", {
        "nav": "assistant_inbox" if inbox_user(request.user) else "assistant", "c": c, "may": may,
        "can_undo": may and ch.can_undo(c), "kind": ch.KINDS.get(c.kind),
        "money": c.params.get("money") if _sees_money(request.user) else None})


class TelegramForm(forms.ModelForm):
    class Meta:
        model = TelegramLink
        fields = ["briefing", "briefing_hour"]


def telegram_page(request):
    """Link this login's own Telegram chat: ask AI help from the phone and get a morning briefing."""
    from . import telegram
    if request.user.is_superuser or not getattr(request.user.profile, "tenant_id", None):
        return redirect("/")
    link = TelegramLink.objects.filter(user=request.user).first()
    bot = telegram.bot_for(request.tenant)
    form = TelegramForm(request.POST if request.POST.get("action") == "settings" else None, instance=link)
    if request.method == "POST":
        action = request.POST.get("action")
        if action == "connect":
            if not bot:
                messages.error(request, "There's no Telegram bot yet. The portal owner adds one on Alerts.")
            else:
                telegram.new_code(request.user)
            return redirect("telegram")
        if action == "disconnect" and link:
            telegram.unlink(link)
            log(request.user, "telegram.unlink", str(request.user))
            messages.success(request, "Telegram is unlinked. The bot won't answer that chat any more.")
            return redirect("telegram")
        if action == "settings" and link and form.is_valid():
            form.save()
            messages.success(request, "Saved.")
            return redirect("telegram")
    waiting = link and not link.linked and link.code and link.code_expires and link.code_expires > timezone.now()
    return render(request, "assistant/telegram.html", {
        "link": link, "bot": bot, "form": form, "waiting": waiting, "nav": "telegram",
        "bot_name": telegram.bot_name(bot) if waiting else "", "ai_on": engine.configured() and request.tenant.assistant_enabled,
        "own_bot": bool(bot and bot.tenant_id)})
