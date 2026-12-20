"""AI help: portal isolation, what each login may see, proposals that wait for approval, and the
chat pages. The Anthropic API is replaced by a scripted fake, so no test calls the internet."""
import json
from datetime import timedelta
from unittest import mock

from anthropic.types.beta import BetaMessage
from django.core import mail
from django.test import TestCase, override_settings
from django.utils import timezone

from assistant import engine, tools
from assistant.changes import KINDS
from assistant.models import ChangeRequest, ChatMessage, Conversation
from core import tenancy
from core.models import ActivityLog, Profile
from crm.models import Account, HttpEndpoint, SmppUser
from sms.models import BlockRule, Message
from tests.base import PortalMixin, make_login, make_portal
from tests.explain_audit import missing

USAGE = {"input_tokens": 1000, "output_tokens": 50, "cache_read_input_tokens": 400, "cache_creation_input_tokens": 0}


def reply(content, stop="end_turn"):
    return BetaMessage.model_validate({"id": "msg_x", "type": "message", "role": "assistant",
                                       "model": "claude-opus-5-5", "content": content, "stop_reason": stop,
                                       "stop_sequence": None, "usage": USAGE})


def say(text):
    return reply([{"type": "text", "text": text}])


def call(name, args, tid="toolu_1"):
    return reply([{"type": "thinking", "thinking": "", "signature": "sig-abc"},
                  {"type": "tool_use", "id": tid, "name": name, "input": args}], "tool_use")


class FakeAPI:
    """Stands in for anthropic.Anthropic(): returns the scripted replies in order."""

    def __init__(self, *script):
        self.script, self.calls = list(script), []
        self.beta = self
        self.messages = self

    def create(self, **kw):
        self.calls.append(json.loads(json.dumps(kw, default=str)))
        return self.script.pop(0)

    def tool_results(self, n):
        """The tool results sent back in call n (0-based)."""
        last = self.calls[n]["messages"][-1]["content"]
        return [json.loads(r["content"]) for r in last]


@override_settings(ANTHROPIC_API_KEY="test-key", EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
                   EMAIL_HOST="smtp.test", SITE_URL="https://switch.test")
class AssistantTests(PortalMixin, TestCase):
    def setUp(self):
        self.tenant.assistant_enabled = True
        self.tenant.save()
        self.owner = make_login("owner", self.tenant)
        self.sup = Account.objects.create(title="Acme Supplier", is_supplier=True)
        self.cli = Account.objects.create(title="Beta Client", is_client=True)
        self.bind = SmppUser.objects.create(account=self.sup, title="Acme main", username="acme01", password="pw",
                                            enabled=False)
        self.cli_bind = SmppUser.objects.create(account=self.cli, title="Beta rx", username="beta01", password="pw",
                                                role=SmppUser.CLIENT, ip="1.2.3.4")
        self.ep = HttpEndpoint.objects.create(account=self.cli, title="Beta web", url="https://beta.example.com/sms")
        # Another portal with its own bind and SMS, which nobody here may ever see.
        self.other = make_portal("Other portal")
        with tenancy.use_tenant(self.other):
            oacc = Account.objects.create(title="Secret Co", is_supplier=True, is_client=True)
            self.secret = SmppUser.objects.create(account=oacc, title="Secret bind", username="secret01",
                                                  password="pw")
            Message.objects.create(received_at=timezone.now(), supplier=oacc, client=oacc, source="447700900111",
                                   destination="447700900222", body="secret text")

    def chat(self, user, text, api, conv=None):
        conv = conv or Conversation.objects.create(user=user, topic=text)
        ChatMessage.objects.create(conversation=conv, role="user", text=text)
        conv.history = list(conv.history) + [{"role": "user", "content": text}]
        conv.status = Conversation.THINKING
        conv.save()
        return engine.answer(conv.pk, api)

    def test_stream_publishes_partial_text_to_the_chat(self):
        conv = Conversation.objects.create(user=self.owner, topic="Streaming")
        self.client.force_login(self.owner)
        test = self

        class StreamingAPI(FakeAPI):
            def stream(api, **kwargs):
                response = api.create(**kwargs)

                class Stream:
                    def __enter__(self):
                        return self

                    def __exit__(self, *exc):
                        return False

                    @property
                    def text_stream(self):
                        yield "First"
                        partial = ChatMessage.objects.get(conversation=conv, role=ChatMessage.ASSISTANT)
                        test.assertEqual(partial.text, "First")
                        live = test.client.get(f"/help/{conv.pk}/live/").json()
                        test.assertEqual(live["status"], Conversation.THINKING)
                        test.assertIn("First", live["messages"][-1]["html"])
                        yield " second"
                        partial.refresh_from_db()
                        test.assertEqual(partial.text, "First")
                        yield " third"
                        partial.refresh_from_db()
                        test.assertEqual(partial.text, "First second third")

                    def get_final_message(self):
                        return response

                return Stream()

        with mock.patch("assistant.engine.monotonic", side_effect=[0, 0.2, 0.6]):
            answered = self.chat(self.owner, "Stream a reply", StreamingAPI(say("First second third")), conv)
        self.assertEqual(answered.status, Conversation.READY)
        messages = ChatMessage.objects.filter(conversation=conv, role=ChatMessage.ASSISTANT)
        self.assertEqual(messages.count(), 1)
        self.assertEqual(messages.get().text, "First second third")

    # --- isolation and permissions ---------------------------------------------------------

    def test_lookups_never_see_another_portal(self):
        api = FakeAPI(call("list_binds", {}), call("bind_history", {"bind_type": "smpp_user",
                                                                    "bind_id": self.secret.pk}, "toolu_2"),
                      call("find_inbound_sms", {"hours": 48}, "toolu_3"), say("Here's what I found."))
        conv = self.chat(self.owner, "What binds do we have?", api)
        self.assertEqual(conv.status, Conversation.READY)
        binds = api.tool_results(1)[0]["binds"]
        self.assertEqual({b["title"] for b in binds}, {"Acme main", "Beta rx", "Beta web"})
        self.assertIn("error", api.tool_results(2)[0])
        self.assertEqual(api.tool_results(3)[0]["messages"], [])
        everything = json.dumps(api.calls)
        self.assertNotIn("Secret", everything)
        self.assertNotIn("secret text", everything)

    def test_client_login_sees_only_its_own_account(self):
        u = make_login("cl", self.tenant, role=Profile.ROLE_CLIENT, account=self.cli)
        Message.objects.create(received_at=timezone.now(), supplier=self.sup, client=self.cli, source="447700900001",
                               destination="447700900002", body="Your code is 123456", http_endpoint=self.ep)
        Message.objects.create(received_at=timezone.now(), supplier=self.sup, source="447700900003",
                               destination="447700900004", body="not theirs")
        ctx = tools.Ctx(u)
        names = {d["name"] for d in tools.definitions(ctx)}
        self.assertNotIn("list_block_rules", names)
        self.assertNotIn("route_plans", names)
        self.assertEqual({b["title"] for b in tools.list_binds(ctx)["binds"]}, {"Beta rx", "Beta web"})
        msgs = tools.find_inbound_sms(ctx)["messages"]
        self.assertEqual(len(msgs), 1)
        self.assertNotIn("supplier", msgs[0])
        self.assertNotIn("rate_in", msgs[0])
        self.assertIn("######", msgs[0]["text_outside_data"])   # one-time code hidden
        self.assertEqual(tools.run(ctx, "list_block_rules", {})[1], True)
        self.assertEqual(tools.run(ctx, "bind_history", {"bind_type": "smpp_user", "bind_id": self.bind.pk})[1], True)

    def test_team_member_without_money_gets_no_money(self):
        u = make_login("m1", self.tenant, role=Profile.ROLE_MEMBER, sections=["customers", "sms"], can_edit=False)
        ctx = tools.Ctx(u)
        names = {d["name"] for d in tools.definitions(ctx)}
        self.assertNotIn("statement", names)
        self.assertNotIn("find_outbound_sms", names)
        Message.objects.create(received_at=timezone.now(), supplier=self.sup, client=self.cli, source="1",
                               destination="447700900002", rate_in="0.01")
        self.assertNotIn("rate_in", tools.find_inbound_sms(ctx)["messages"][0])
        self.assertIn("No Money section", engine.who_is_asking(Conversation(user=u, tenant=self.tenant)))

    # --- proposals -------------------------------------------------------------------------

    def propose(self, user, kind, params):
        api = FakeAPI(call("propose_change", {"kind": kind, "params": params, "reason": "It is switched off."}),
                      say("I've asked for that; it's waiting for approval."))
        conv = self.chat(user, "My bind is down", api)
        return conv, api.tool_results(1)[0]

    def test_proposal_changes_nothing_until_an_owner_approves_then_undo(self):
        conv, out = self.propose(self.owner, "set_bind_enabled",
                                 {"bind_type": "smpp_user", "id": self.bind.pk, "enabled": True})
        c = ChangeRequest.objects.get()
        self.assertEqual(out["request_id"], c.pk)
        self.assertEqual(c.status, c.PENDING)
        self.bind.refresh_from_db()
        self.assertFalse(self.bind.enabled)                      # nothing happened yet
        self.assertTrue(any("Approve a fix?" in m.subject for m in mail.outbox))
        self.client.force_login(self.owner)
        r = self.client.post(f"/help/changes/{c.pk}/", {"action": "approve"})
        self.assertEqual(r.status_code, 302)
        self.bind.refresh_from_db()
        self.assertTrue(self.bind.enabled)
        c.refresh_from_db()
        self.assertEqual((c.status, c.decided_by), (c.APPLIED, self.owner))
        self.assertTrue(ActivityLog.objects.filter(via="assistant", action="assistant.set_bind_enabled").exists())
        self.assertTrue(conv.messages.filter(text__startswith="Update: Done").exists())
        self.client.post(f"/help/changes/{c.pk}/", {"action": "undo"})
        self.bind.refresh_from_db()
        self.assertFalse(self.bind.enabled)
        c.refresh_from_db()
        self.assertEqual(c.status, c.UNDONE)

    def test_out_of_date_or_expired_proposals_are_not_applied(self):
        self.propose(self.owner, "set_allowed_ips", {"bind_type": "smpp_user", "id": self.cli_bind.pk,
                                                     "allowed_ips": "5.6.7.8"})
        c = ChangeRequest.objects.get()
        SmppUser.objects.filter(pk=self.cli_bind.pk).update(ip="9.9.9.9")   # someone changed it meanwhile
        self.client.force_login(self.owner)
        self.client.post(f"/help/changes/{c.pk}/", {"action": "approve"})
        c.refresh_from_db()
        self.assertEqual(c.status, c.STALE)
        self.cli_bind.refresh_from_db()
        self.assertEqual(self.cli_bind.ip, "9.9.9.9")
        c2 = ChangeRequest.objects.create(requested_by=self.owner, kind="set_bind_enabled",
                                          params={"bind_type": "smpp_user", "id": self.bind.pk,
                                                  "after": {"enabled": True}},
                                          before={"enabled": False}, summary="x",
                                          expires_at=timezone.now() - timedelta(minutes=1))
        self.client.post(f"/help/changes/{c2.pk}/", {"action": "approve"})
        c2.refresh_from_db()
        self.assertEqual(c2.status, c2.EXPIRED)
        self.bind.refresh_from_db()
        self.assertFalse(self.bind.enabled)

    def test_who_may_approve(self):
        client_user = make_login("cl2", self.tenant, role=Profile.ROLE_CLIENT, account=self.cli)
        self.propose(client_user, "set_allowed_ips", {"bind_type": "smpp_user", "id": self.cli_bind.pk,
                                                      "allowed_ips": "5.6.7.8"})
        c = ChangeRequest.objects.get()
        viewer = make_login("view", self.tenant, role=Profile.ROLE_MEMBER, sections=["customers"], can_edit=False)
        no_section = make_login("nosec", self.tenant, role=Profile.ROLE_MEMBER, sections=["sms"])
        for u in (client_user, viewer, no_section):
            self.client.force_login(u)
            self.client.post(f"/help/changes/{c.pk}/", {"action": "approve"})
            c.refresh_from_db()
            self.assertEqual(c.status, c.PENDING, u.username)
        self.client.force_login(make_login("editor", self.tenant, role=Profile.ROLE_MEMBER, sections=["customers"]))
        self.client.post(f"/help/changes/{c.pk}/", {"action": "approve"})
        self.cli_bind.refresh_from_db()
        self.assertEqual(self.cli_bind.ip, "5.6.7.8")

    def test_clients_cannot_propose_changes_to_other_accounts_or_off_list_things(self):
        u = make_login("cl3", self.tenant, role=Profile.ROLE_CLIENT, account=self.cli)
        ctx = tools.Ctx(u)
        out, err = tools.run(ctx, "propose_change", {"kind": "set_bind_enabled", "reason": "r",
                                                     "params": {"bind_type": "smpp_user", "id": self.bind.pk,
                                                                "enabled": True}})
        self.assertTrue(err)
        out, err = tools.run(ctx, "propose_change", {"kind": "set_block_rule_paused", "reason": "r",
                                                     "params": {"id": 1, "paused": True}})
        self.assertTrue(err)
        out, err = tools.run(tools.Ctx(self.owner), "propose_change", {"kind": "set_rate", "params": {}, "reason": "r"})
        self.assertTrue(err)
        self.assertNotIn("set_rate", KINDS)
        self.assertFalse(ChangeRequest.objects.exists())

    def test_paused_block_rule_blocks_nothing_and_can_be_proposed(self):
        r = BlockRule.objects.create(rule_type=BlockRule.SENDER, value="SPAM")
        self.assertEqual(BlockRule.blocks("SPAM", "447700900001"), r)
        self.propose(self.owner, "set_block_rule_paused", {"id": r.pk, "paused": True})
        self.client.force_login(self.owner)
        self.client.post(f"/help/changes/{ChangeRequest.objects.get().pk}/", {"action": "approve"})
        self.assertIsNone(BlockRule.blocks("SPAM", "447700900001"))

    def test_list_block_rules_counts_recent_blocks(self):
        r = BlockRule.objects.create(rule_type=BlockRule.SENDER, value="SPAM")
        Message.objects.create(received_at=timezone.now(), supplier=self.sup, source="SPAM",
                               destination="447700900001", body="x", block_rule=r)
        out, err = tools.run(tools.Ctx(self.owner), "list_block_rules", {})
        self.assertFalse(err, out)
        self.assertEqual(tools.list_block_rules(tools.Ctx(self.owner))["rules"][0]["blocked_last_30_days"], 1)

    def test_retry_failed_sms(self):
        m = Message.objects.create(received_at=timezone.now(), supplier=self.sup, client=self.cli, source="1",
                                   destination="447700900002", status=Message.FAILED, http_endpoint=self.ep)
        self.propose(self.owner, "retry_failed_sms", {"message_ids": [str(m.uuid)]})
        c = ChangeRequest.objects.get()
        self.client.force_login(self.owner)
        with mock.patch("sms.routing.forward", return_value=True) as fwd:
            self.client.post(f"/help/changes/{c.pk}/", {"action": "approve"})
        self.assertEqual(fwd.call_count, 1)
        c.refresh_from_db()
        self.assertEqual(c.status, c.APPLIED)
        self.assertIn("1 of 1", c.result)

    # --- the engine ------------------------------------------------------------------------

    def test_follow_up_resends_the_whole_conversation_unchanged(self):
        self.tenant.ai_plan = "premium"   # Opus: has the server-side fallback
        self.tenant.save()
        api = FakeAPI(call("switch_status", {}), say("Our side is up."), say("You're welcome."))
        conv = self.chat(self.owner, "Is our side up?", api)
        conv = self.chat(self.owner, "Thanks", api, conv)
        sent = api.calls[2]["messages"]
        self.assertEqual(sent[0]["content"][0], {"type": "text", "text": "Is our side up?"})
        self.assertIn("(Asked ", sent[0]["content"][1]["text"])
        self.assertEqual(sent[0], api.calls[0]["messages"][0])   # stamped once, then resent as it was
        self.assertEqual(sent[1]["content"][0], {"type": "thinking", "thinking": "", "signature": "sig-abc"})
        self.assertEqual(sent[-1]["content"][0], {"type": "text", "text": "Thanks"})
        # The instructions are the same on every turn, so earlier reasoning stays valid and cached.
        self.assertEqual(api.calls[0]["system"], api.calls[2]["system"])
        self.assertEqual(api.calls[0]["tools"], api.calls[2]["tools"])
        self.assertEqual(api.calls[0]["fallbacks"], "default")
        self.assertEqual(api.calls[0]["system"][0]["cache_control"], {"type": "ephemeral"})
        self.assertEqual(list(conv.messages.values_list("text", flat=True)),
                         ["Is our side up?", "Our side is up.", "Thanks", "You're welcome."])
        self.assertEqual(conv.input_tokens, 3000)
        self.assertGreater(conv.cost_usd, 0)

    def test_old_chat_whose_reasoning_no_longer_matches_is_resent_without_it(self):
        class BadRequest(Exception):   # shaped like anthropic.BadRequestError
            status_code = 400
        bound = BadRequest("messages.1.content.0: Invalid `signature` in `thinking` block. The block is bound "
                           "to a different conversation")

        class Refuses(FakeAPI):
            def create(self, **kw):
                if not self.calls or any(b.get("type") == "thinking" for m in kw["messages"]
                                         if m["role"] == "assistant" for b in m["content"]):
                    if len(self.calls) == 2:
                        self.calls.append(json.loads(json.dumps(kw, default=str)))
                        raise bound
                return super().create(**kw)

        api = Refuses(call("switch_status", {}), say("Up."), say("Still up."))
        conv = self.chat(self.owner, "Up?", api)
        conv = self.chat(self.owner, "And now?", api, conv)
        self.assertEqual(conv.status, Conversation.READY)
        self.assertEqual(conv.messages.last().text, "Still up.")
        resent = api.calls[3]["messages"]
        self.assertFalse([b for m in resent if m["role"] == "assistant" for b in m["content"]
                          if b["type"] == "thinking"])

    def test_guide_is_read_on_demand(self):
        api = FakeAPI(call("read_guide", {"topics": ["Blocking rules"]}), say("Done."))
        self.chat(self.owner, "How do block rules work?", api)
        self.assertIn("Blocking rules", api.tool_results(1)[0]["sections"])
        system = api.calls[0]["system"][0]["text"]
        self.assertIn("Safety rules for the assistant", system)
        self.assertIn("- Blocking rules", system)
        self.assertLess(len(system), 12000)   # the whole guide is not sent with every chat
        self.assertIn("read_guide", [t["name"] for t in api.calls[0]["tools"]])

    def test_a_crashing_lookup_does_not_sink_the_answer(self):
        with mock.patch.dict(tools.TOOLS, {"switch_status": (mock.Mock(side_effect=KeyError("x")),
                                                             *tools.TOOLS["switch_status"][1:])}):
            api = FakeAPI(call("switch_status", {}), say("Couldn't check."))
            conv = self.chat(self.owner, "Up?", api)
        self.assertEqual(conv.status, Conversation.READY)
        self.assertIn("problem on our side", api.tool_results(1)[0]["error"])

    def test_refusal_and_errors_give_a_plain_answer(self):
        conv = self.chat(self.owner, "x", FakeAPI(reply([], "refusal")))
        self.assertIn("Send to support", conv.messages.last().text)
        conv = self.chat(self.owner, "y", FakeAPI())   # the fake has nothing left: raises
        self.assertEqual(conv.status, Conversation.FAILED)
        self.assertIn("went wrong", conv.messages.last().text)

    # --- pages -----------------------------------------------------------------------------

    def test_send_queues_a_chat_and_respects_the_daily_limit(self):
        self.client.force_login(self.owner)
        r = self.client.post("/help/send/", {"text": "My bind is down", "from": "/binds/"})
        conv = Conversation.objects.get()
        self.assertRedirects(r, f"/help/?c={conv.pk}")
        self.assertEqual((conv.status, conv.page), (Conversation.THINKING, "/binds/"))
        self.assertEqual(engine.pending(), [conv.pk])
        self.tenant.assistant_daily_limit = 1
        self.tenant.save()
        self.client.post("/help/send/", {"text": "another"})
        self.assertEqual(Conversation.objects.count(), 1)

    def test_off_unless_switched_on_for_the_portal(self):
        self.tenant.assistant_enabled = False
        self.tenant.save()
        self.client.force_login(self.owner)
        self.assertEqual(self.client.get("/help/").status_code, 403)
        self.assertNotContains(self.client.get("/"), "Ask Ruta")
        self.tenant.assistant_enabled = True
        self.tenant.save()
        self.assertContains(self.client.get("/"), "Ask Ruta")

    def test_send_to_support_emails_owners_and_shows_in_inbox(self):
        u = make_login("cl4", self.tenant, role=Profile.ROLE_CLIENT, account=self.cli)
        conv = self.chat(u, "Where is my SMS?", FakeAPI(say("I couldn't find it.")))
        self.client.force_login(u)
        self.client.post(f"/help/{conv.pk}/escalate/", {"note": "urgent"})
        self.assertTrue(any("Support request" in m.subject and "owner@example.com" in m.to for m in mail.outbox))
        self.assertEqual(self.client.get("/help/inbox/").status_code, 403)   # clients have no inbox
        self.client.force_login(self.owner)
        self.assertContains(self.client.get("/help/inbox/"), "Where is my SMS?")
        self.client.post(f"/help/chats/{conv.pk}/")
        conv.refresh_from_db()
        self.assertIsNotNone(conv.handled_at)

    def test_people_only_open_their_own_chats(self):
        conv = self.chat(self.owner, "private", FakeAPI(say("ok")))
        self.client.force_login(make_login("m2", self.tenant, role=Profile.ROLE_MEMBER, can_edit=False))
        self.assertEqual(self.client.get(f"/help/?c={conv.pk}").status_code, 404)
        self.assertEqual(self.client.get(f"/help/chats/{conv.pk}/").status_code, 404)

    def test_every_page_explains_itself(self):
        conv = self.chat(self.owner, "hello", FakeAPI(say("hi")))
        self.propose(self.owner, "set_bind_enabled", {"bind_type": "smpp_user", "id": self.bind.pk, "enabled": True})
        c = ChangeRequest.objects.get()
        conv.escalated_at = timezone.now()
        conv.save()
        self.client.force_login(self.owner)
        for url in ["/help/", f"/help/?c={conv.pk}", "/help/?topic=bind", "/help/inbox/", f"/help/chats/{conv.pk}/",
                    f"/help/changes/{c.pk}/"]:
            r = self.client.get(url)
            self.assertEqual(r.status_code, 200, url)
            self.assertEqual(missing(r.content.decode(), r.resolver_match.url_name), [], url)
        u = make_login("cl5", self.tenant, role=Profile.ROLE_CLIENT, account=self.cli)
        self.client.force_login(u)
        r = self.client.get("/help/")
        self.assertEqual(missing(r.content.decode(), "assistant", is_client=True), [])
