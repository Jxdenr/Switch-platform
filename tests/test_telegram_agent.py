"""AI help in Telegram (assistant/telegram.py): linking with a one-time code, questions into AI help, answers back,
read-only from Telegram, and the morning briefing. The Bot API is replaced by a fake that records calls."""
from datetime import timedelta
from decimal import Decimal
from unittest import mock

from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone

from assistant import engine, telegram
from assistant.models import ChatMessage, Conversation, TelegramLink
from core.models import Profile
from crm.models import Account
from monitor.models import AlertSettings
from tests.base import PortalMixin, make_login
from voice.models import Call


class FakeBot:
    def __init__(self):
        self.sent, self.updates = [], []

    def __call__(self, token, method, payload=None, timeout=10):
        if method == "getUpdates":
            out = [u for u in self.updates if u["update_id"] > payload["offset"] - 1]
            return out
        if method == "getMe":
            return {"username": "konekta_bot"}
        if method == "sendMessage":
            self.sent.append((payload["chat_id"], payload["text"]))
        return {}

    def say(self, chat_id, text, kind="private"):
        n = len(self.updates) + 1
        self.updates.append({"update_id": n, "message": {"chat": {"id": chat_id, "type": kind}, "text": text}})

    def last(self):
        return self.sent[-1][1] if self.sent else ""


@override_settings(ANTHROPIC_API_KEY="test", SITE_URL="https://switch.example.com")
class TelegramAgent(PortalMixin, TestCase):
    def setUp(self):
        call_command("seed_lookups", verbosity=0)
        self.tenant.assistant_enabled = True
        self.tenant.save()
        self.owner = make_login("owner", self.tenant)
        AlertSettings.objects.create(tenant=self.tenant, telegram_bot_token="123:abc")
        self.bot = FakeBot()
        p = mock.patch.object(telegram, "call", self.bot)
        p.start()
        self.addCleanup(p.stop)

    def link(self, user=None, chat=555):
        user = user or self.owner
        link = telegram.new_code(user)
        self.bot.say(chat, f"/start {link.code}")
        telegram.poll()
        link.refresh_from_db()
        return link

    def test_link_with_code_only_in_private_chat(self):
        code = telegram.new_code(self.owner).code
        self.bot.say(-100, f"/start {code}", kind="group")
        telegram.poll()
        self.assertFalse(TelegramLink.objects.get(user=self.owner).linked)
        self.bot.say(555, "/start WRONG")
        telegram.poll()
        self.assertIn("isn't right", self.bot.last())
        self.bot.say(555, f"/start {code}")
        telegram.poll()
        link = TelegramLink.objects.get(user=self.owner)
        self.assertEqual(link.chat_id, "555")
        self.assertEqual(link.code, "")
        self.assertIn("Linked to Test portal", self.bot.last())

    def test_unlinked_chat_is_told_how_to_link(self):
        telegram.new_code(self.owner)
        self.bot.say(999, "how are my binds?")
        telegram.poll()
        self.assertIn("isn't linked", self.bot.last())
        self.assertFalse(Conversation.objects.exists())

    def test_question_goes_to_ai_help_read_only_and_answer_comes_back(self):
        self.link()
        self.bot.say(555, "which binds are down?")
        telegram.poll()
        conv = Conversation.objects.get()
        self.assertEqual((conv.status, conv.telegram_chat, conv.page), (Conversation.THINKING, "555", "Telegram"))
        ctx = engine.chat_ctx(conv)
        self.assertTrue(ctx.read_only)
        self.assertIn("Telegram", engine.who_is_asking(conv))

        def fake_answer(c, api):
            c.status = Conversation.READY
            ChatMessage.objects.create(conversation=c, role=ChatMessage.ASSISTANT,
                                       text="**All up.** See [Bind status](/binds/).")
        with mock.patch.object(engine, "_answer", fake_answer):
            engine.answer(conv.pk, api=object())
        self.assertEqual(self.bot.last(), "All up. See Bind status (https://switch.example.com/binds/).")
        # A follow-up within 30 minutes continues the same chat.
        self.bot.say(555, "and yesterday?")
        telegram.poll()
        self.assertEqual(Conversation.objects.count(), 1)

    def test_each_login_has_its_own_chat_and_stop_unlinks(self):
        member = make_login("noc", self.tenant, role=Profile.ROLE_MEMBER, sections=["customers"])
        self.link()
        self.link(member, chat=777)
        self.assertEqual(TelegramLink.objects.exclude(chat_id="").count(), 2)
        self.bot.say(777, "/stop")
        telegram.poll()
        self.assertFalse(TelegramLink.objects.get(user=member).linked)
        self.assertTrue(TelegramLink.objects.get(user=self.owner).linked)

    def test_ai_off_says_so(self):
        self.tenant.assistant_enabled = False
        self.tenant.save()
        self.link()
        self.bot.say(555, "hi")
        telegram.poll()
        self.assertIn("isn't switched on", self.bot.last())

    def test_briefing_once_a_day_with_money_only_for_money_logins(self):
        sup = Account.objects.create(title="Core Telecom", is_supplier=True)
        Call.objects.create(uuid="b1", start_stamp=timezone.now() - timedelta(days=1), number_called="49301",
                            supplier=sup, billsec=60, billable_seconds=60, currency="GBP", service="Carried on",
                            due_in=Decimal("0.50"), due_out=Decimal("0.30"))
        link = self.link()
        late = timezone.now().replace(hour=23, minute=0)
        with mock.patch.object(timezone, "now", return_value=late):
            self.assertEqual(telegram.briefings(late), 1)
            self.assertEqual(telegram.briefings(late), 0)  # once a day
        text = self.bot.last()
        self.assertIn("Good morning", text)
        self.assertIn("Yesterday's money", text)
        member = make_login("noc2", self.tenant, role=Profile.ROLE_MEMBER, sections=["customers"])
        mlink = self.link(member, chat=888)
        self.assertNotIn("money", telegram.briefing_text(mlink).lower())
        link.briefing = False
        link.save()

    def test_page_connect_and_unlink(self):
        self.client.force_login(self.owner)
        r = self.client.get("/account/telegram/")
        self.assertContains(r, "Connect Telegram")
        self.client.post("/account/telegram/", {"action": "connect"})
        r = self.client.get("/account/telegram/")
        code = TelegramLink.objects.get(user=self.owner).code
        self.assertContains(r, f"/start {code}")
        self.assertContains(r, "https://t.me/konekta_bot?start=")
        self.bot.say(555, f"/start {code}")
        telegram.poll()
        self.assertContains(self.client.get("/account/telegram/"), "Linked")
        self.client.post("/account/telegram/", {"action": "disconnect"})
        self.assertFalse(TelegramLink.objects.get(user=self.owner).linked)

    def test_platform_bot_when_portal_has_none(self):
        AlertSettings.objects.filter(tenant=self.tenant).update(telegram_bot_token="")
        self.assertIsNone(telegram.bot_for(self.tenant))
        AlertSettings.objects.create(tenant=None, telegram_bot_token="999:plat")
        self.assertEqual(telegram.bot_for(self.tenant).telegram_bot_token, "999:plat")

    def test_plain_text(self):
        self.assertEqual(telegram.plain("| A | B |\n|---|---|\n| 1 | 2 |"), "A · B\n\n1 · 2".replace("\n\n", "\n"))
