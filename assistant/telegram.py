"""AI help in Telegram: each login links its own chat with the portal's bot, asks questions from the phone, and
can get a morning briefing.

* Which bot: the portal's own (Alerts settings) if it has one, else the platform admin's bot.
* Linking: the person presses "Connect Telegram" in the portal, gets a one-time code (15 minutes) and sends
  `/start CODE` to the bot from a private chat. Only then is that chat tied to their login.
* Questions go into the normal AI help (same rights as the login, same daily limit). In Telegram it only looks
  things up: it can suggest a change, and the person makes it in the portal.
* Read by polling Telegram (getUpdates) from the AI help service, so no public webhook is needed.
* Morning briefing: built from the same figures as the dashboard, no AI, sent once a day at the chosen hour.
"""
import logging
import re
import secrets
from datetime import timedelta

import requests
from django.conf import settings
from django.db import transaction
from django.utils import timezone

from core import tenancy
from monitor.models import AlertSettings
from monitor.notify import TELEGRAM_API

from .models import ChatMessage, Conversation, TelegramLink

logger = logging.getLogger("assistant")
CODE_MINUTES = 15
FOLLOW_ON_MINUTES = 30  # a question within this long of the last one continues the same chat
MAX_TEXT = 4000
HELP = ("Ask me anything about your switch, for example \"which binds are down?\", \"how did voice do yesterday?\" "
        "or \"what did we make on SMS last month?\". /briefing sends this morning's summary now. /new starts a "
        "fresh chat. /stop unlinks this chat.")


# ------------------------------------------------------------------ Telegram API

def call(token, method, payload=None, timeout=10):
    """One Bot API call. Returns the result, or None (and logs why)."""
    from core.environment import outbound_allowed
    url = f"{TELEGRAM_API}/bot{token}/{method}"
    if not outbound_allowed(url):
        logger.info("Telegram %s not sent: this copy may not reach api.telegram.org", method)
        return None
    try:
        r = requests.post(url, json=payload or {}, timeout=timeout, allow_redirects=False)
        body = r.json()
    except (requests.RequestException, ValueError) as ex:
        logger.warning("Telegram %s failed: %s", method, type(ex).__name__)
        return None
    if not body.get("ok"):
        logger.warning("Telegram %s refused: %s", method, body.get("description", r.status_code))
        return None
    return body.get("result")


def plain(text):
    """The chat's Markdown as plain text for Telegram: no **, no tables, links as 'words (address)'."""
    base = (settings.SITE_URL or "").rstrip("/")
    text = re.sub(r"\*\*(.+?)\*\*", r"\1", text or "")
    text = re.sub(r"(?<!\w)\*(?!\s)(.+?)(?<!\s)\*(?!\w)", r"\1", text)
    text = re.sub(r"`([^`]+)`", r"\1", text)
    text = re.sub(r"^#+\s*", "", text, flags=re.M)

    def link(m):
        words, url = m.group(1), m.group(2)
        if url.startswith("/"):
            url = base + url if base else ""
        return f"{words} ({url})" if url else words
    text = re.sub(r"\[([^\]]+)\]\(([^)\s]+)\)", link, text)
    text = re.sub(r"^\|?\s*:?-{3,}.*$", "", text, flags=re.M)  # table rules
    text = re.sub(r"^\|(.*)\|\s*$", lambda m: " · ".join(c.strip() for c in m.group(1).split("|")), text, flags=re.M)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def send(token, chat_id, text):
    text = plain(text)
    ok = True
    while text:
        part, text = text[:MAX_TEXT], text[MAX_TEXT:]
        ok = call(token, "sendMessage", {"chat_id": chat_id, "text": part, "disable_web_page_preview": True}) \
            is not None and ok
    return ok


# ------------------------------------------------------------------ bots and linking

def bot_for(tenant):
    """The portal's own bot if it set one up on Alerts, else the platform admin's. None if neither."""
    own = AlertSettings.objects.filter(tenant=tenant).exclude(telegram_bot_token="").first()
    return own or AlertSettings.objects.filter(tenant__isnull=True).exclude(telegram_bot_token="").order_by("pk").first()


def bot_name(bot):
    me = call(bot.telegram_bot_token, "getMe") if bot else None
    return (me or {}).get("username", "")


def new_code(user):
    """A fresh one-time code for this login (replaces any earlier one). Returns the link."""
    tenant = user.profile.tenant
    link, _ = TelegramLink.objects.get_or_create(user=user)
    link.bot = bot_for(tenant)
    link.code = secrets.token_hex(4).upper()
    link.code_expires = timezone.now() + timedelta(minutes=CODE_MINUTES)
    link.save()
    return link


def unlink(link, say=True):
    token = link.bot.telegram_bot_token if link.bot else ""
    chat = link.chat_id
    link.chat_id, link.code, link.linked_at, link.conversation = "", "", None, None
    link.save()
    if say and token and chat:
        send(token, chat, "This chat is no longer linked to the portal. Link it again from the portal's "
                          "Telegram page whenever you like.")


# ------------------------------------------------------------------ reading messages

def bots_in_use():
    """Bots with a linked chat, or someone waiting to link one."""
    from django.db.models import Q
    ids = set(TelegramLink.unscoped.exclude(bot__isnull=True).filter(
        ~Q(chat_id="") | Q(code_expires__gt=timezone.now())).values_list("bot_id", flat=True))
    return list(AlertSettings.objects.filter(pk__in=ids).exclude(telegram_bot_token=""))


def poll():
    """Read new messages for every bot someone has linked (or is linking) and act on them."""
    done = 0
    for bot in bots_in_use():
        updates = call(bot.telegram_bot_token, "getUpdates",
                       {"offset": bot.telegram_offset + 1, "timeout": 0, "allowed_updates": ["message"]}) or []
        for u in updates:
            try:
                handle(bot, u)
            except Exception:  # noqa: BLE001 - one bad message mustn't stop the rest
                logger.exception("Telegram update %s failed", u.get("update_id"))
            AlertSettings.objects.filter(pk=bot.pk).update(telegram_offset=u["update_id"])
            bot.telegram_offset = u["update_id"]
            done += 1
    return done


def handle(bot, update):
    msg = update.get("message") or {}
    chat = msg.get("chat") or {}
    text = (msg.get("text") or "").strip()
    if not text or chat.get("type") != "private":
        return  # groups and channels never talk to the AI: only a person's own chat
    chat_id, token = str(chat["id"]), bot.telegram_bot_token
    if text.startswith("/start"):
        return _start(bot, chat_id, text[6:].strip())
    link = TelegramLink.unscoped.select_related("user__profile", "tenant").filter(bot=bot, chat_id=chat_id).first()
    if not link:
        return send(token, chat_id, "This chat isn't linked to a portal login yet. In the portal, open "
                                    "Telegram (from your name, top right), press Connect, and send the code here.")
    cmd = text.split()[0].lower()
    if cmd == "/stop":
        return unlink(link)
    if cmd == "/help":
        return send(token, chat_id, HELP)
    with tenancy.use_tenant(link.tenant_id):
        if cmd == "/briefing":
            return send(token, chat_id, briefing_text(link))
        if cmd == "/new":
            link.conversation = None
            link.save(update_fields=["conversation"])
            return send(token, chat_id, "OK, starting a fresh chat. What would you like to know?")
        return ask(link, text)


def _start(bot, chat_id, code):
    token = bot.telegram_bot_token
    link = TelegramLink.unscoped.select_related("user").filter(
        bot=bot, code=code.upper(), code_expires__gt=timezone.now()).first() if code else None
    if not link:
        return send(token, chat_id, "That code isn't right or has run out. In the portal, open Telegram and press "
                                    "Connect for a new one, then send /start followed by the code.")
    with transaction.atomic():
        TelegramLink.unscoped.filter(bot=bot, chat_id=chat_id).exclude(pk=link.pk).update(chat_id="", linked_at=None)
        link.chat_id, link.code, link.code_expires, link.linked_at = chat_id, "", None, timezone.now()
        link.save()
    from core.models import log
    log(link.user, "telegram.link", str(link.user), tenant=link.tenant_id)
    send(token, chat_id, f"Linked to {link.tenant.name} as {link.user.get_full_name() or link.user.email}. "
                         f"{HELP}")


def ask(link, text):
    """Put the question into AI help. The AI help service answers it and sends the answer back here."""
    from . import engine
    from .views import _chats_today
    token, tenant, user = link.bot.telegram_bot_token, link.tenant, link.user
    if not engine.configured() or not tenant.assistant_enabled:
        return send(token, link.chat_id, "AI help isn't switched on for this portal yet. The morning briefing "
                                         "still works: /briefing.")
    if not user.is_active:
        return unlink(link)
    conv = link.conversation
    fresh = (conv and conv.status != Conversation.THINKING
             and conv.updated_at > timezone.now() - timedelta(minutes=FOLLOW_ON_MINUTES)
             and conv.messages.filter(role=ChatMessage.USER).count() < settings.ASSISTANT_MAX_MESSAGES)
    if conv and conv.status == Conversation.THINKING:
        return send(token, link.chat_id, "Still working on your last question...")
    if not fresh:
        if _chats_today(tenant) >= tenant.assistant_daily_limit:
            return send(token, link.chat_id, "Your portal has used today's AI help chats. Try again tomorrow.")
        from core.access import client_account
        conv = Conversation.objects.create(user=user, account=client_account(user), topic=text[:120],
                                           page="Telegram", telegram_chat=link.chat_id)
        link.conversation = conv
        link.save(update_fields=["conversation"])
    ChatMessage.objects.create(conversation=conv, role=ChatMessage.USER, text=text[:4000])
    conv.history = list(conv.history) + [{"role": "user", "content": text[:4000]}]
    conv.status, conv.updated_at = Conversation.THINKING, timezone.now()
    conv.save()
    call(token, "sendChatAction", {"chat_id": link.chat_id, "action": "typing"})


def deliver(conv):
    """After AI help answered a Telegram question, send the answer to that chat."""
    if not conv.telegram_chat:
        return
    link = TelegramLink.unscoped.select_related("bot").filter(user_id=conv.user_id, chat_id=conv.telegram_chat).first()
    if not link or not link.bot:
        return
    last = conv.messages.filter(role=ChatMessage.ASSISTANT).order_by("-at", "-pk").first()
    if last:
        send(link.bot.telegram_bot_token, link.chat_id, last.text)


# ------------------------------------------------------------------ morning briefing

def _money_line(label, d_in, d_out, cur):
    m = d_in - d_out
    pct = f" ({100 * m / d_in:.1f}%)" if d_in else ""
    return f"{label}: in {d_in:,.2f}, out {d_out:,.2f}, kept {m:,.2f}{pct} {cur}".rstrip()


def briefing_text(link, now=None):
    """Yesterday and right now, for this login's rights. Plain words, no AI."""
    from core import attention
    from core.access import can, client_account
    from core.models import SECTION_KEYS
    from core.timezones import portal_time
    user, tenant = link.user, link.tenant
    with portal_time(tenant):
        now = timezone.localtime(now or timezone.now())
        day_end = now.replace(hour=0, minute=0, second=0, microsecond=0)
        day_start = day_end - timedelta(days=1)
        lines = [f"Good morning. {tenant.name}, {now:%A %-d %B}."]
        if client_account(user):
            return lines[0] + " Your statements and records are in the portal."
        see = {k: can(user, k) for k in SECTION_KEYS}
        items = attention.items(user, see, now=now)
        down = [i for i in items if i.get("kind") == "bind"]
        rest = [i for i in items if i.get("kind") != "bind"]
        if can(user, "customers"):
            lines.append("Connections: all up." if not down else
                         f"Connections: {len(down)} need a look: " + "; ".join(i["title"] for i in down[:5]) + ".")
        if rest:
            lines.append("Needs attention:")
            lines += [f"- {i['title']}" for i in rest[:5]]
        elif any(see.values()):
            lines.append("Nothing else needs attention.")
        if can(user, "money"):
            lines.append("Yesterday's money:")
            lines += _money(user, day_start, day_end)
        lines.append("Reply with any question, e.g. \"why did that bind drop?\".")
    return "\n".join(lines)


def _money(user, start, end):
    from core import dashboard
    from core.access import can
    out = []
    t = dashboard.totals(start, end, "sms")
    if t["sms"]:
        out.append("- " + _money_line(f"SMS to our numbers ({t['sms']:,})", t["due_in"], t["due_out"],
                                      dashboard.main_currency(start, end, "sms")))
    if can(user, "wholesale"):
        from wholesale import profit as sp
        from wholesale.models import wholesale_currency
        s = sp.summary(1, now=end)["total"]
        if s["messages"]:
            out.append("- " + _money_line(f"Outbound SMS ({s['messages']:,})", s["revenue"], s["cost"],
                                          wholesale_currency()))
    if can(user, "voice"):
        from voice import profit as vp
        v = vp.summary(1, now=end, start=start)
        for p in v["products"].values():
            if p["total"]["calls"]:
                out.append("- " + _money_line(f"{p['title']} ({p['total']['minutes']:,} min)", p["total"]["revenue"],
                                              p["total"]["cost"], v["currency"]))
    return out or ["- No billed traffic."]


def briefings(now=None):
    """Send each linked login's briefing once a day, at or after their hour (portal time)."""
    from core.timezones import zone_of
    now = now or timezone.now()
    sent = 0
    for link in TelegramLink.unscoped.select_related("tenant", "user__profile", "bot").exclude(chat_id="").filter(
            briefing=True, user__is_active=True):
        local = now.astimezone(zone_of(link.tenant))
        if local.hour < link.briefing_hour or link.last_briefing == local.date() or not link.bot:
            continue
        with tenancy.use_tenant(link.tenant_id):
            try:
                text = briefing_text(link, now)
            except Exception:  # noqa: BLE001
                logger.exception("Briefing for %s failed", link.user_id)
                continue
        TelegramLink.unscoped.filter(pk=link.pk).update(last_briefing=local.date())
        send(link.bot.telegram_bot_token, link.chat_id, text)
        sent += 1
    return sent
