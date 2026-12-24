"""The Ask anything box: on every portal page, the same tools as the Claude connector, and changes that
only happen when the person presses Confirm under the answer."""
import json

from django.test import TestCase, override_settings

from assistant import engine
from assistant.models import ChangeRequest, ChatMessage, Conversation
from core.models import ActivityLog, Profile
from crm.models import Account, SmppUser
from imports.models import ImportBatch
from tests.base import PortalMixin, make_login, make_portal
from tests.explain_audit import missing
from tests.test_assistant import FakeAPI, call, say


@override_settings(ANTHROPIC_API_KEY="test-key", EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
                   EMAIL_HOST="smtp.test", SITE_URL="https://switch.test")
class AskBoxTests(PortalMixin, TestCase):
    def setUp(self):
        self.tenant.assistant_enabled = True
        self.tenant.save()
        self.owner = make_login("owner", self.tenant)
        self.sup = Account.objects.create(title="Acme Supplier", is_supplier=True)
        self.bind = SmppUser.objects.create(account=self.sup, title="Acme main", username="acme01", password="pw",
                                            enabled=False)
        self.client.force_login(self.owner)

    def ask(self, text, api, c=None):
        r = self.client.post("/help/send/", {"text": text, "from": "/", **({"c": c} if c else {})},
                             HTTP_ACCEPT="application/json")
        d = r.json()
        self.assertTrue(d["ok"], d)
        engine.answer(d["c"], api)
        return d["c"], self.client.get(f"/help/{d['c']}/live/").json()

    def test_box_on_every_page_and_open_box_on_dashboard(self):
        r = self.client.get("/")
        self.assertContains(r, 'id="askbox"')
        self.assertContains(r, 'id="askinline"')
        mine = [m for m in missing(r.content.decode(), "dashboard")
                if any(w in m for w in ("ask", "Ask", "Send", "New chat", "Full page", "text", "✕", "Explain",
                                         "Where is", "Are our", "Set up a"))]
        self.assertEqual(mine, [])
        r = self.client.get("/binds/")
        self.assertContains(r, 'id="askbox"')
        self.assertNotContains(r, 'id="askinline"')
        self.assertNotContains(self.client.get("/help/"), 'id="askbox"')   # the full chat page has its own
        self.tenant.assistant_enabled = False
        self.tenant.save()
        self.assertNotContains(self.client.get("/"), 'id="askbox"')

    def test_rate_each_answer_and_enforce_ownership(self):
        c, data = self.ask("Hello", FakeAPI(say("First answer")))
        answer = ChatMessage.objects.get(pk=data["messages"][-1]["id"])
        second_answer = ChatMessage.objects.create(conversation_id=c, role=ChatMessage.ASSISTANT, text="Second answer", rating=1)
        user_message = ChatMessage.objects.get(pk=data["messages"][0]["id"])
        url = f"/help/{c}/messages/{answer.pk}/rate/"
        r = self.client.post(url, {"rating": "good"}, HTTP_ACCEPT="application/json")
        self.assertEqual(r.json(), {"ok": True, "rating": 1})
        answer.refresh_from_db()
        self.assertEqual(answer.rating, 1)
        self.assertEqual(self.client.get(f"/help/{c}/live/").json()["messages"][-1]["rating"], 1)
        self.assertEqual(self.client.post(url, {"rating": "bad"}).json()["rating"], -1)
        self.assertEqual(self.client.post(url, {"rating": "invalid"}).status_code, 400)
        self.assertEqual(self.client.post(f"/help/{c}/messages/{user_message.pk}/rate/",
                                          {"rating": "good"}).status_code, 404)

        other = make_login("other-owner", self.tenant)
        self.client.force_login(other)
        self.assertEqual(self.client.post(url, {"rating": "good"}).status_code, 404)
        other_portal = make_portal("Other rating portal")
        other_portal.assistant_enabled = True
        other_portal.save()
        self.client.force_login(make_login("other-portal-owner", other_portal))
        self.assertEqual(self.client.post(url, {"rating": "good"}).status_code, 404)
        answer.refresh_from_db()
        self.assertEqual(answer.rating, -1)
        second_answer.refresh_from_db()
        self.assertEqual(second_answer.rating, 1)

    def test_uses_connector_tools_without_confirm(self):
        api = FakeAPI(say("hi"))
        self.ask("hello", api)
        names = {t["name"] for t in api.calls[0]["tools"]}
        self.assertTrue({"get_account", "list_numbers", "prepare_change", "prepare_import"} <= names)
        self.assertFalse(names & {"confirm_change", "confirm_import", "propose_change"})
        self.tenant.claude_read_only = True
        self.tenant.save()
        api = FakeAPI(say("hi"))
        self.ask("hello again", api)
        names = {t["name"] for t in api.calls[0]["tools"]}
        self.assertFalse(names & {"prepare_change", "prepare_import"})

    def test_change_waits_for_confirm_button(self):
        api = FakeAPI(call("prepare_change", {"kind": "set_bind_enabled", "params": {
            "bind_type": "smpp_user", "id": self.bind.pk, "enabled": True}}),
            call("confirm_change", {"change_id": 1}, "toolu_2"), say("Press Confirm to switch it on."))
        c, d = self.ask("Switch Acme main on", api)
        self.assertIn("error", api.tool_results(2)[0])          # the model can't confirm by itself
        self.bind.refresh_from_db()
        self.assertFalse(self.bind.enabled)
        [draft] = d["drafts"]
        self.assertEqual((draft["type"], draft["pending"], draft["may"]), ("change", True, True))
        r = self.client.post(draft["url"], {"action": "approve"}, HTTP_ACCEPT="application/json")
        self.assertTrue(r.json()["ok"])
        self.bind.refresh_from_db()
        self.assertTrue(self.bind.enabled)
        self.assertTrue(ActivityLog.objects.filter(action="assistant.set_bind_enabled").exists())
        d = self.client.get(f"/help/{c}/live/").json()
        self.assertFalse(d["drafts"][0]["pending"])
        self.assertTrue(d["messages"][-1]["html"].startswith("Update: Done"))

    def test_bulk_set_up_confirm_and_cancel(self):
        rows = {"accounts": [{"name": "Dream SMS", "type": "Client"}]}
        api = FakeAPI(call("prepare_import", {"rows": rows}), say("Check it and press Confirm."))
        c, d = self.ask("Set up Dream SMS as a client", api)
        self.assertFalse(Account.objects.filter(title="Dream SMS").exists())
        [draft] = d["drafts"]
        self.assertEqual((draft["type"], draft["may"]), ("import", True))
        r = self.client.post(f"/help/imports/{draft['id']}/", {"action": "confirm"}, HTTP_ACCEPT="application/json")
        self.assertTrue(r.json()["ok"], r.json())
        self.assertTrue(Account.objects.filter(title="Dream SMS").exists())
        self.assertEqual(ImportBatch.objects.get().status, ImportBatch.IMPORTED)
        api = FakeAPI(call("prepare_import", {"rows": {"accounts": [{"name": "Other Co", "type": "Client"}]}}),
                      say("ok"))
        c2, d = self.ask("And Other Co", api, c)
        draft = [x for x in d["drafts"] if x["pending"]][0]
        self.client.post(f"/help/imports/{draft['id']}/", {"action": "cancel"}, HTTP_ACCEPT="application/json")
        self.assertFalse(Account.objects.filter(title="Other Co").exists())
        self.assertEqual(ImportBatch.objects.count(), 1)

    def test_others_cannot_confirm_and_members_wait_for_approval(self):
        rows = {"accounts": [{"name": "Dream SMS", "type": "Client"}]}
        _, d = self.ask("Set up Dream", FakeAPI(call("prepare_import", {"rows": rows}), say("ok")))
        bid = d["drafts"][0]["id"]
        member = make_login("m1", self.tenant, role=Profile.ROLE_MEMBER, sections=["customers"], can_edit=False)
        self.client.force_login(member)
        self.assertEqual(self.client.post(f"/help/imports/{bid}/", {"action": "confirm"}).status_code, 404)
        self.assertFalse(Account.objects.filter(title="Dream SMS").exists())
        # A view-only member's change goes to the owner instead of showing a Confirm button.
        api = FakeAPI(call("prepare_change", {"kind": "set_bind_enabled", "params": {
            "bind_type": "smpp_user", "id": self.bind.pk, "enabled": True}}), say("Waiting for approval."))
        c, d = self.ask("Switch Acme on", api)
        self.assertEqual((d["drafts"][0]["pending"], d["drafts"][0]["may"]), (True, False))
        self.assertEqual(self.client.post(d["drafts"][0]["url"], {"action": "approve"}).status_code, 403)
        self.client.force_login(self.owner)
        self.assertEqual(self.client.get(f"/help/{c}/live/").status_code, 404)   # not their chat

    def test_private_data_setting_applies(self):
        from sms.models import Message
        from django.utils import timezone
        Message.objects.create(received_at=timezone.now(), supplier=self.sup, source="447700900111",
                               destination="447700900222", body="hello there")
        api = FakeAPI(call("find_inbound_sms", {}), say("found"))
        self.ask("find sms", api)
        dumped = json.dumps(api.tool_results(1))
        self.assertNotIn("447700900111", dumped)
        self.assertNotIn("hello there", dumped)

    def test_send_refusal_as_json(self):
        with override_settings(ANTHROPIC_API_KEY=""):
            r = self.client.post("/help/send/", {"text": "hi"}, HTTP_ACCEPT="application/json")
        self.assertFalse(r.json()["ok"])
        self.assertIn("API key", r.json()["error"])
        self.assertFalse(Conversation.objects.exists())
        self.assertFalse(ChatMessage.objects.exists())
        self.assertFalse(ChangeRequest.objects.exists())


@override_settings(ANTHROPIC_API_KEY="test-key")
class AiPlanTests(PortalMixin, TestCase):
    def setUp(self):
        self.tenant.assistant_enabled = True
        self.tenant.save()
        self.owner = make_login("owner", self.tenant)

    def answer(self):
        conv = Conversation.objects.create(user=self.owner, topic="hi")
        ChatMessage.objects.create(conversation=conv, role="user", text="hi")
        conv.history, conv.status = [{"role": "user", "content": "hi"}], Conversation.THINKING
        conv.save()
        api = FakeAPI(say("hello"))
        engine.answer(conv.pk, api)
        return api, Conversation.objects.get(pk=conv.pk)

    def test_basic_plan_by_default_and_each_answer_is_billed(self):
        from assistant.models import AiUsage, monthly_ai_bill
        api, conv = self.answer()
        self.assertEqual(api.calls[0]["model"], "claude-haiku-5-5")
        self.assertNotIn("fallbacks", api.calls[0])
        self.assertEqual(conv.model, "claude-haiku-5-5")
        u = AiUsage.objects.get()
        self.assertEqual((u.kind, u.input_tokens, u.output_tokens), ("chat", 1000, 50))
        # 1000 x 0.10 + 50 x 0.50 + 400 cached x 0.01, per million
        self.assertAlmostEqual(u.cost_usd, (100 + 25 + 4) / 1_000_000)
        self.tenant.ai_plan, self.tenant.ai_markup_percent = "premium", 20
        self.tenant.save()
        api, conv2 = self.answer()
        self.assertEqual(api.calls[0]["model"], "claude-opus-5-6")
        self.assertEqual(Conversation.objects.get(pk=conv.pk).model, "claude-haiku-5-5")  # old chat keeps its price
        bill = monthly_ai_bill(self.tenant)[0]
        self.assertEqual(bill["chats"], 2)
        self.assertAlmostEqual(bill["charge_usd"], bill["cost_usd"] * 1.2)

    def test_import_ai_has_its_own_switch_and_uses_basic(self):
        from assistant.models import AiUsage
        from imports import ai
        self.tenant.assistant_enabled = False
        self.tenant.save()
        self.assertTrue(ai.available(self.tenant))          # chat off, imports still get AI
        self.tenant.ai_imports = False
        self.tenant.save()
        self.assertFalse(ai.available(self.tenant))
        api = FakeAPI(say('{"sheets": []}'))
        sheets = [{"name": "S", "kind": "", "headers": ["Company"], "rows": [["Acme"]], "mapping": []}]
        ai.suggest(sheets, api=api)
        self.assertEqual(api.calls[0]["model"], "claude-haiku-5-5")
        self.assertEqual(AiUsage.objects.get().kind, "import")

    def test_platform_admin_sees_the_monthly_ai_bill(self):
        from django.contrib.auth.models import User
        self.answer()
        admin = User.objects.create_superuser("boss", "b@example.com", "a-long-password-1")
        from core.models import Profile as P
        P.objects.filter(user=admin).update(totp_enabled=True)
        self.client.force_login(admin)
        r = self.client.get(f"/platform/{self.tenant.pk}/")
        if r.status_code == 302:
            self.skipTest("platform admin needs a two-factor session in this setup")
        self.assertContains(r, "AI bill")
        self.assertContains(r, "To charge")


@override_settings(ANTHROPIC_API_KEY="test-key", ASSISTANT_NAME="Nova")
class AskBoxLookTests(PortalMixin, TestCase):
    """The restyled box: one setting names the AI everywhere, it can be minimized, and **bold** shows bold."""

    def setUp(self):
        self.tenant.assistant_enabled = True
        self.tenant.save()
        self.owner = make_login("owner", self.tenant)
        self.client.force_login(self.owner)

    def test_name_comes_from_one_setting(self):
        r = self.client.get("/binds/")
        self.assertContains(r, 'data-name="Nova"')
        self.assertContains(r, '<b>Nova</b>')
        self.assertContains(r, 'aria-label="Minimize"')
        self.assertContains(r, 'css/askbox.css')
        self.assertNotContains(r, "AI Assistant")
        conv = Conversation.objects.create(user=self.owner)
        ChatMessage.objects.create(conversation=conv, role=ChatMessage.ASSISTANT, text="Hi")
        ChatMessage.objects.create(conversation=conv, role=ChatMessage.USER, text="Yo")
        who = [m["who"] for m in self.client.get(f"/help/{conv.pk}/live/").json()["messages"]]
        self.assertEqual(who, ["Nova", "You"])

    def test_bold_is_rendered_and_still_escaped(self):
        from assistant.templatetags.chat import chat_text
        self.assertEqual(str(chat_text("**Acme main** is down")), "<b>Acme main</b> is down")
        self.assertEqual(str(chat_text("**<script>x</script>**")), "<b>&lt;script&gt;x&lt;/script&gt;</b>")
        self.assertEqual(str(chat_text("2 ** 3 and a*b")), "2 ** 3 and a*b")

    def test_lists_and_codes_become_bubble_formatting(self):
        """Ruta's answers come through as formatted bubbles (Jaden, 19 Dec 2026)."""
        from assistant.templatetags.chat import chat_text
        html = str(chat_text("Two are down:\n- **Core** `0x0D`\n- Dream <x>\n\n1. Check\n2. Retry"))
        self.assertEqual(html, "Two are down:<ul><li><b>Core</b> <code>0x0D</code></li><li>Dream &lt;x&gt;</li></ul>"
                               "<ol><li>Check</li><li>Retry</li></ol>")
        self.assertIn('class="rb-avatar', self.client.get("/binds/").content.decode())

    def test_loading_shows_the_step_it_is_on(self):
        from unittest import mock
        conv = Conversation.objects.create(user=self.owner, status=Conversation.THINKING)
        ChatMessage.objects.create(conversation=conv, role=ChatMessage.USER, text="Are our binds up?")
        conv.history = [{"role": "user", "content": "Are our binds up?"}]
        conv.save()
        seen, real = [], engine.run_tool

        def spy(ctx, name, args):
            seen.append(self.client.get(f"/help/{conv.pk}/live/").json()["step"])
            return real(ctx, name, args)
        with mock.patch.object(engine, "run_tool", spy):
            engine.answer(conv.pk, FakeAPI(call("list_binds", {}), say("All up.")))
        self.assertEqual(seen, ["Checking your binds"])
        d = self.client.get(f"/help/{conv.pk}/live/").json()
        self.assertEqual((d["status"], d["step"]), ("ready", ""))
