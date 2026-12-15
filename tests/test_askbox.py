"""The Ask anything box: on every portal page, the same tools as the Claude connector, and changes that
only happen when the person presses Confirm under the answer."""
import json

from django.test import TestCase, override_settings

from assistant import engine
from assistant.models import ChangeRequest, ChatMessage, Conversation
from core.models import ActivityLog, Profile
from crm.models import Account, SmppUser
from imports.models import ImportBatch
from tests.base import PortalMixin, make_login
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
