"""AI help and the Claude connector can take a Supplier's request for a send-back code, work out the exact
code (decimal vs hex, ESME_ names, their own screen words), show what we've really been answering, and change
it only after a person confirms."""
import datetime

from django.core.management import call_command
from django.test import TestCase

from assistant import changes
from assistant.models import ChangeRequest
from assistant.sendback import parse_smpp, read_request, smpp_fields
from assistant.tools import Ctx, ToolError
from assistant.tools import run as assistant_run
from connector import tools as ct
from core.models import ActivityLog, Profile
from crm.models import Account
from sms import refusals
from sms.models import SentBack
from tests.base import PortalMixin, make_login


def values(result):
    return [r["value"] for r in result["readings"]]


class ReadingRequests(TestCase):
    def test_mmds_request_finds_0x45(self):
        r = read_request("Should be Route failed / SMS-69 ESME_RSUBMITFAIL")
        self.assertEqual(r["readings"][0]["value"], "0x45", "the named code that 69 (decimal) matches comes first")
        self.assertTrue(r["readings"][0]["matches_name"])
        self.assertNotIn("0x69", values(r), "69 read as hex doesn't match the name, so it's left out")
        self.assertTrue(any("guess" in n for n in r["notes"]), "screen words are flagged as a guess")

    def test_bare_number_is_flagged_as_ambiguous(self):
        r = read_request("please use 69")
        self.assertEqual(values(r)[:2], ["0x45", "0x69"])
        self.assertTrue(any("decimal" in n and "hex" in n for n in r["notes"]))

    def test_hex_and_names(self):
        self.assertEqual(values(read_request("send 0x0000000B"))[0], "0x0B")
        self.assertEqual(values(read_request("ESME_RINVDSTADR please"))[0], "0x0B")
        self.assertIn("isn't an SMPP standard name", " ".join(read_request("ESME_RNOPE")["notes"]))

    def test_503_both_ways_and_sip(self):
        self.assertEqual(values(read_request("503"))[:2], ["0x1F7", "0x503"])
        self.assertIn("503", values(read_request("for calls send SIP 503")))

    def test_nothing_found(self):
        self.assertIn("Ask them for the exact code", read_request("it's wrong, fix it")["notes"][0])

    def test_parse_refuses_ambiguous_decimal(self):
        self.assertEqual(parse_smpp("esme_rsubmitfail"), 0x45)
        self.assertEqual(parse_smpp("0x45"), 0x45)
        with self.assertRaises(ToolError):
            parse_smpp("69")
        with self.assertRaises(ToolError):
            parse_smpp("0x0")

    def test_list_options_used_when_they_fit(self):
        self.assertEqual(smpp_fields("0x45"), {"send_back_smpp": "0x45", "send_back_smpp_custom": ""})
        self.assertEqual(smpp_fields("0x000001F7")["send_back_smpp"], "0x1F7")
        self.assertEqual(smpp_fields("0x503")["send_back_smpp"], "0x503")
        self.assertEqual(smpp_fields("0x400"), {"send_back_smpp": "custom", "send_back_smpp_custom": "0x400"})


class SendBackChanges(PortalMixin, TestCase):
    def setUp(self):
        call_command("seed_lookups", verbosity=0)
        refusals.forget()
        self.owner = make_login("owner", self.tenant)
        self.mmd = Account.objects.create(title="MMD", is_supplier=True, send_back_smpp="0x1F7")
        today = datetime.date.today()
        SentBack.objects.create(day=today, supplier=self.mmd, country="EG", channel="sms", code="smpp:0x1F7", count=40)
        SentBack.objects.create(day=today, supplier=self.mmd, country="GB", channel="sms", code="smpp:0x1F7", count=2)

    def test_check_shows_setting_history_and_meaning(self):
        res, err = assistant_run(Ctx(self.owner), "send_back_check",
                                 {"supplier_id": self.mmd.pk, "asked_for": "SMS-69 ESME_RSUBMITFAIL"})
        self.assertFalse(err, res)
        self.assertIn("0x1F7", res["now_set_to"]["smpp"])
        self.assertEqual(res["what_we_actually_sent"][0]["count"], 42)
        self.assertEqual(res["their_request_could_mean"]["readings"][0]["value"], "0x45")
        self.assertIn("can't see the Supplier's screen", res["honesty"])
        self.assertIn("relabel", res["watch_for"])

    def test_unknown_supplier_is_refused(self):
        res, err = assistant_run(Ctx(self.owner), "send_back_check", {"supplier_id": 99999})
        self.assertTrue(err)

    def test_connector_changes_only_after_confirm(self):
        ctx = Ctx(self.owner)
        res, err = ct.run(ctx, "prepare_change", {"kind": "set_send_back",
                                                   "params": {"id": self.mmd.pk, "smpp": "ESME_RSUBMITFAIL"},
                                                   "reason": "MMD asked for it", "source": "email from MMD"})
        self.assertFalse(err, res)
        self.assertIn("0x1F7", res["summary"])
        self.assertIn("0x45 Submit failed (ESME_RSUBMITFAIL)", res["summary"])
        self.mmd.refresh_from_db()
        self.assertEqual(self.mmd.send_back_smpp, "0x1F7", "prepare changes nothing")
        res, err = ct.run(ctx, "confirm_change", {"change_id": res["change_id"]})
        self.assertFalse(err, res)
        self.mmd.refresh_from_db()
        self.assertEqual(self.mmd.send_back_smpp, "0x45")
        self.assertEqual(refusals.smpp_code(self.mmd), "smpp:0x45")
        self.assertTrue(ActivityLog.objects.filter(action="connector.set_send_back").exists())

        c = ChangeRequest.objects.get()
        ok, msg = changes.undo(c, self.owner)
        self.assertTrue(ok, msg)
        self.mmd.refresh_from_db()
        self.assertEqual(self.mmd.send_back_smpp, "0x1F7")

    def test_custom_code_and_sip(self):
        ctx = Ctx(self.owner)
        res, err = ct.run(ctx, "prepare_change", {"kind": "set_send_back",
                                                   "params": {"id": self.mmd.pk, "smpp": "0x400", "sip": 503}})
        self.assertFalse(err, res)
        ct.run(ctx, "confirm_change", {"change_id": res["change_id"]})
        self.mmd.refresh_from_db()
        self.assertEqual((self.mmd.send_back_smpp, self.mmd.send_back_smpp_custom, self.mmd.send_back_sip),
                         ("custom", "0x400", 503))

    def test_refuses_unclear_or_same_or_not_a_supplier(self):
        ctx = Ctx(self.owner)
        res, err = ct.run(ctx, "prepare_change", {"kind": "set_send_back", "params": {"id": self.mmd.pk, "smpp": "69"}})
        self.assertTrue(err)
        self.assertIn("ambiguous", res["error"])
        res, err = ct.run(ctx, "prepare_change", {"kind": "set_send_back",
                                                   "params": {"id": self.mmd.pk, "smpp": "0x000001F7"}})
        self.assertTrue(err)
        self.assertIn("already", res["error"])
        res, err = ct.run(ctx, "prepare_change", {"kind": "set_send_back", "params": {"id": self.mmd.pk, "sip": 999}})
        self.assertTrue(err)
        client = Account.objects.create(title="Dream", is_client=True)
        res, err = ct.run(ctx, "prepare_change", {"kind": "set_send_back", "params": {"id": client.pk, "smpp": "0x0B"}})
        self.assertTrue(err)

    def test_in_portal_ai_help_may_propose_it(self):
        names = changes.propose_tool(Ctx(self.owner))["input_schema"]["properties"]["kind"]["enum"]
        self.assertIn("set_send_back", names)

    def test_member_without_edit_rights_sends_it_to_the_owner(self):
        viewer = make_login("viewer", self.tenant, role=Profile.ROLE_MEMBER, can_edit=False)
        ctx = Ctx(viewer)
        res, err = ct.run(ctx, "prepare_change", {"kind": "set_send_back", "params": {"id": self.mmd.pk, "smpp": "0x0B"}})
        self.assertFalse(err, res)
        self.assertFalse(res["you_can_confirm"])
        ct.run(ctx, "confirm_change", {"change_id": res["change_id"]})
        self.mmd.refresh_from_db()
        self.assertEqual(self.mmd.send_back_smpp, "0x1F7")

    def test_form_hint_says_whatever_the_supplier_asks(self):
        f = Account._meta.get_field("send_back_smpp")
        self.assertIn("whatever the Supplier asks for", f.help_text)
        self.assertIn("common default", f.help_text)
