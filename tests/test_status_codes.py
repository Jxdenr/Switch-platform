"""Real telecom status codes: complete lists with meanings, captured at every hop, shown and
filterable on records and stats, and readable by the AI help agent."""
from datetime import datetime, timezone as dt_tz
from decimal import Decimal
from unittest import mock

import requests
from django.core.management import call_command
from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone

from core import codes
from tests.base import PortalMixin, make_login, public_dns
from tests.test_wholesale import fields, world


class CodeListTests(SimpleTestCase):
    def test_lists_are_the_complete_standards(self):
        # SMPP 3.4 (48 codes) + SMPP 5.0 (19 codes)
        self.assertEqual(len(codes.SMPP), 67)
        self.assertEqual(codes.SMPP[0x58][0], "ESME_RTHROTTLED")
        self.assertEqual(codes.SMPP[0x112][0], "ESME_RINVBCASTCHANIND")
        # IANA SIP response codes registry
        for c in (100, 180, 183, 200, 403, 404, 408, 425, 480, 486, 487, 488, 503, 603, 607, 608):
            self.assertIn(c, codes.SIP)
        self.assertEqual(len(codes.SIP), 75)
        # every receipt state SMPP defines
        self.assertEqual(set(codes.DLR_STAT), {"ENROUTE", "DELIVRD", "EXPIRED", "DELETED", "UNDELIV", "ACCEPTD",
                                               "UNKNOWN", "REJECTD", "SKIPPED"})
        # Q.850, including the causes FreeSWITCH names
        for n in (1, 3, 16, 17, 18, 19, 21, 27, 28, 31, 34, 38, 41, 42, 44, 58, 88, 102, 111, 127):
            self.assertIn(n, codes.Q850)
        self.assertIn("MEDIA_TIMEOUT", codes.FS_EXTRA)
        for table in (codes.HTTP, codes.SIP, codes.MAP):
            for v in table.values():
                self.assertTrue(v[-2] if table is codes.MAP else v[1])  # every code has a meaning
        for fam, _, _ in codes.FAMILIES:
            for c in codes.catalogue(fam):
                self.assertTrue(c.meaning and c.label, c.key)
                self.assertIn(c.kind, (codes.OK, codes.INFO, codes.TEMP, codes.PERM))

    def test_explain_reads_every_family(self):
        self.assertEqual(codes.explain("sip:503").label, "503 Service Unavailable")
        self.assertIn("couldn't take the call", codes.explain("sip:503").meaning)
        self.assertEqual(codes.explain("smpp:0x58").label, "0x58 ESME_RTHROTTLED")
        self.assertEqual(codes.explain("smpp:0x0B").kind, codes.PERM)
        self.assertEqual(codes.explain("q850:17").label, "17 USER_BUSY")
        self.assertEqual(codes.explain("fs:NORMAL_CLEARING").key, "q850:16")
        self.assertEqual(codes.explain("stat:UNDELIV").tone, "bad")
        self.assertEqual(codes.explain("err:027").label, "027 absentSubscriber")
        self.assertIn("own list may differ", codes.explain("err:027").meaning)  # honest: vendor specific
        self.assertEqual(codes.explain("err:000").kind, codes.OK)
        self.assertEqual(codes.explain("neterr:3:1").label, "GSM 1 unknownSubscriber")
        self.assertEqual(codes.explain("http:429").kind, codes.TEMP)
        # unknown values are labelled honestly, never guessed
        self.assertIn("carrier's own", codes.explain("smpp:0x401").meaning.lower())
        self.assertIn("Not a registered code", codes.explain("sip:499").meaning)
        self.assertIn("ask them", codes.explain("err:Z9").meaning)

    def test_hangup_and_sip_reading(self):
        self.assertEqual(codes.hangup_key("USER_BUSY", 17), "q850:17")
        self.assertEqual(codes.hangup_key("ORIGINATOR_CANCEL", None), "fs:ORIGINATOR_CANCEL")
        self.assertEqual(codes.hangup_key("", 34), "q850:34")
        self.assertEqual(codes.sip_from_cause("sip:486"), 486)
        self.assertIsNone(codes.sip_from_cause("q850:16"))

    def test_search(self):
        self.assertIn("smpp:0x58", [c.key for c in codes.search("throttled")])
        self.assertIn("sip:486", [c.key for c in codes.search("busy")])


@override_settings(INGEST_TOKEN="t0k", APP_ENV="production")
class InboundSmsCodeTests(PortalMixin, TestCase):
    def setUp(self):
        public_dns(self)
        from core.models import Country, Currency, PaymentTerms
        from crm.models import Account, HttpEndpoint
        from inventory import services
        from inventory.models import BillingGroup, BillingGroupRate, Number
        call_command("seed_lookups", verbosity=0)
        self.admin = make_login("admin", self.tenant)
        self.client.force_login(self.admin)
        terms = PaymentTerms.objects.get(title="30/45")
        sup = Account.objects.create(title="Sup", is_supplier=True)
        self.cust = Account.objects.create(title="Cust", is_client=True)
        HttpEndpoint.objects.create(account=self.cust, title="hook", url="https://example.com/hook")
        g = BillingGroup.objects.create(supplier=sup, title="UK", country=Country.objects.get(name="United Kingdom"),
                                        currency=Currency.objects.get(code="GBP"))
        BillingGroupRate.objects.create(billing_group=g, slot=1, payment_terms=terms, rate_in=Decimal("0.02"),
                                        rate_out=Decimal("0.01"))
        services.add_numbers(g, ["447700900100"])
        services.allocate(Number.objects.all(), self.cust, terms)

    def _sms(self):
        from sms.models import Message
        self.client.post("/ingest/jasmin/?token=t0k", {"from": "Bank", "to": "447700900100", "content": "hi"})
        return Message.objects.latest("pk")

    def test_client_http_status_is_kept_shown_and_filterable(self):
        from sms import routing
        m = self._sms()
        with mock.patch("sms.routing.requests.post") as post:
            post.return_value.status_code, post.return_value.text = 503, "busy"
            routing.forward(m)
        m.refresh_from_db()
        self.assertEqual((m.status, m.client_code), ("failed", "http:503"))
        ok = self._sms()
        with mock.patch("sms.routing.requests.post") as post:
            post.return_value.status_code = 200
            routing.forward(ok)
        with mock.patch("sms.routing.requests.post", side_effect=requests.Timeout("slow")):
            t = self._sms()
            routing.forward(t)
        t.refresh_from_db()
        self.assertEqual(t.client_code, "net:timeout")

        r = self.client.get("/sms/records/")
        self.assertContains(r, "503 Service Unavailable")
        self.assertContains(r, "Their system is down or overloaded")  # meaning on hover
        self.assertIn(("http:503", "503 Service Unavailable"), [c[:2] for c in r.context["codes"]])
        r = self.client.get("/sms/records/?code=http:503")
        self.assertEqual(r.context["page"].paginator.count, 1)
        r = self.client.get("/sms/stats/")
        self.assertEqual({c.key: n for c, n, p in r.context["codes"]},
                         {"http:503": 1, "http:200": 1, "net:timeout": 1})
        csv = self.client.get("/sms/records/?export=csv&col=client_code").getvalue().decode()
        self.assertIn("503 Service Unavailable", csv)

    def test_records_filters_open_from_the_column_headers(self):
        """Jaden (2026-12-21): no filter toolbar above the table. Each column header opens its own filter,
        the date range sits on the right, and a filter on a hidden column still shows (as a chip) and is kept."""
        from sms import routing
        m = self._sms()
        with mock.patch("sms.routing.requests.post") as post:
            post.return_value.status_code, post.return_value.text = 503, "busy"
            routing.forward(m)
        self._sms()  # a second SMS, never passed on
        r = self.client.get("/sms/records/")
        html = r.content.decode()
        self.assertNotIn('class="filters"', html)
        self.assertIn('class="thf"', html)
        self.assertEqual([k for k, _, _ in r.context["columns"]][:8],
                         ["received_at", "destination", "source", "status", "status_code", "supplier", "client", "body"])
        # Status code filters on what the column shows: the Client's answer once tried, otherwise ours.
        from sms.models import Message
        Message.objects.filter(pk=m.pk).update(supplier_code="smpp:0x00")  # we accepted it; the Client then said 503
        r = self.client.get("/sms/records/")
        opts = [o[0] for o in r.context["hb"]["head"]["status_code"]["filters"][0]["options"]]
        self.assertIn("http:503", opts)
        # Only codes the column actually shows: the passed-on SMS shows 503, not our 0x00 acceptance.
        shown = {Message.objects.get(pk=x.pk).status_code for x in Message.objects.all()}
        self.assertEqual(set(opts), shown - {""})
        self.assertEqual(self.client.get("/sms/records/?status_code=http:503").context["page"].paginator.count, 1)
        # A filter whose column is hidden: shown as a chip, carried as a hidden field so it isn't lost.
        r = self.client.get("/sms/records/?status_code=http:503&col=received_at&col=destination")
        self.assertEqual([a["label"] for a in r.context["hb"]["active"]], ["Status code"])
        self.assertIn(("status_code", "http:503"), r.context["hb"]["keep"])
        self.assertNotIn("status_code", r.context["hb"]["active"][0]["clear"])

    def test_wrong_password_login_records_the_smpp_code(self):
        from crm.models import SmppUser
        from monitor.models import BindEvent
        from sms.smpp_server import RINVPASWD, authenticate
        from asgiref.sync import async_to_sync
        SmppUser.objects.create(account=self.cust, title="c", username="cbind", password="right", role="client")
        _, err = async_to_sync(authenticate)("cbind", "wrong", "198.51.100.9")
        self.assertEqual(err, RINVPASWD)
        e = BindEvent.objects.get()
        self.assertEqual(e.code, "smpp:0x0E")
        self.assertContains(self.client.get("/binds/"), "0x0E ESME_RINVPASWD")


class WholesaleCodeTests(PortalMixin, TestCase):
    def setUp(self):
        world(self)

    def test_every_hop_keeps_its_code(self):
        from wholesale import engine
        from wholesale.models import OutboundMessage as M
        refused = engine.accept(self.cust_acc, fields(dest="12")).message
        self.assertEqual(refused.answer_code, "smpp:0x0B")
        m = engine.accept(self.cust_acc, fields()).message
        self.assertEqual(m.answer_code, "smpp:0x00")
        engine.vendor_failed(m.pk, self.v1.pk, self.b1.pk, "Vendor refused 0x58 ESME_RTHROTTLED", True, "smpp:0x58")
        m.refresh_from_db()
        self.assertEqual((m.vendor_code, m.tried[-1]["code"]), ("smpp:0x58", "smpp:0x58"))
        engine.vendor_accepted(m.pk, self.v1.pk, self.b1.pk, "abc", Decimal("0.01"))
        from wholesale import pdu as wpdu
        tlvs = {wpdu.TLV_NETWORK_ERROR: bytes([3, 0, 27])}
        engine.vendor_receipt(self.v1.pk, self.b1.pk, wpdu.parse_receipt(4, b"id:abc stat:UNDELIV err:027", tlvs))
        m.refresh_from_db()
        self.assertEqual((m.vendor_code, m.stat, m.err, m.network_error), ("smpp:0x00", "UNDELIV", "027", "3:27"))
        engine.dlr_result(m.pk, False, "SMPP error 0x08", "smpp:0x08")
        m.refresh_from_db()
        self.assertEqual(m.dlr_code, "smpp:0x08")

        # the customer's receipt carries the vendor's network error through
        body = wpdu.build_receipt(m.source, m.destination, m.message_id, m.stat, m.err, m.created_at, None,
                                  m.body, m.network_error)
        esm, sm, tl = wpdu.parse_deliver(body)
        self.assertEqual(wpdu.parse_receipt(esm, sm, tl)["network_error"], "3:27")

        admin = make_login("admin", self.tenant)
        self.client.force_login(admin)
        r = self.client.get("/wholesale/messages/")
        for label in ("UNDELIV", "027 absentSubscriber", "GSM 27 absentSubscriber", "0x0B ESME_RINVDSTADR"):
            self.assertContains(r, label)
        r = self.client.get("/wholesale/messages/?code=err:027")
        self.assertEqual(r.context["page"].paginator.count, 1)
        r = self.client.get("/wholesale/messages/?code=smpp:0x0B")
        self.assertEqual(r.context["page"].paginator.object_list.get().status, M.REFUSED)

    def test_ai_help_reads_codes(self):
        from assistant.tools import Ctx, run
        admin = make_login("admin", self.tenant)
        engine_msg = __import__("wholesale.engine", fromlist=["x"]).accept(self.cust_acc, fields(dest="12")).message
        out, err = run(Ctx(admin), "find_outbound_sms", {"message_id": engine_msg.message_id})
        self.assertFalse(err)
        self.assertEqual(out["messages"][0]["codes"]["our_answer_to_customer"], "0x0B ESME_RINVDSTADR")
        # the meaning is sent once for the whole search, not on every record
        self.assertIn("isn't valid", out["code_meanings"]["0x0B ESME_RINVDSTADR"]["meaning"])
        out, err = run(Ctx(admin), "explain_code", {"query": "sip:503"})
        self.assertEqual(out["codes"][0]["retry_may_help"], True)
        out, _ = run(Ctx(admin), "explain_code", {"query": "throttled"})
        self.assertIn("smpp:0x58", [c["code"] for c in out["codes"]])


@override_settings(INGEST_TOKEN="t0k")
class VoiceCodeTests(PortalMixin, TestCase):
    def setUp(self):
        call_command("seed_lookups", verbosity=0)
        self.client.force_login(make_login("admin", self.tenant))

    def test_cdrs_page_shows_and_filters_codes(self):
        from voice.models import Call
        now = timezone.now()
        for uuid, cause, q, sip, secs in [("a", "USER_BUSY", 17, 486, 0), ("b", "NORMAL_TEMPORARY_FAILURE", 41, 503, 0),
                                          ("c", "NORMAL_CLEARING", 16, 200, 30), ("d", "MEDIA_TIMEOUT", None, None, 9)]:
            Call.objects.create(uuid=uuid, start_stamp=now, number_called="447700900100", hangup_cause=cause,
                                hangup_cause_q850=q, sip_code=sip, billsec=secs)
        r = self.client.get("/voice/cdrs/")
        for label in ("17 USER_BUSY", "SIP 503 Service Unavailable", "MEDIA_TIMEOUT", "SIP 486 Busy Here"):
            self.assertContains(r, label)
        self.assertEqual(self.client.get("/voice/cdrs/?sip=sip:503").context["page"].paginator.count, 1)
        self.assertEqual(self.client.get("/voice/cdrs/?cause=q850:17").context["page"].paginator.count, 1)
        self.assertEqual(self.client.get("/voice/cdrs/?cause=fs:MEDIA_TIMEOUT").context["page"].paginator.count, 1)
        r = self.client.get("/voice/stats/")
        self.assertEqual({c.key: n for c, n, p in r.context["causes"]},
                         {"q850:17": 1, "q850:41": 1, "q850:16": 1, "fs:MEDIA_TIMEOUT": 1})
        self.assertEqual(len(r.context["sips"]), 3)

    def test_freeswitch_json_reads_sip(self):
        from voice.billing import from_freeswitch_json
        d = from_freeswitch_json({"variables": {"uuid": "x", "sip_term_status": "486"}})
        self.assertEqual(d["sip_code"], 486)
        d = from_freeswitch_json({"variables": {"uuid": "x", "proto_specific_hangup_cause": "sip:503"}})
        self.assertEqual(d["sip_code"], 503)
        d = from_freeswitch_json({"variables": {"uuid": "x", "last_bridge_proto_specific_hangup_cause": "sip:404"}})
        self.assertEqual(d["sip_code"], 404)
        d = from_freeswitch_json({"variables": {"uuid": "x", "billsec": "20"}})
        self.assertEqual(d["sip_code"], 200)


class CodesPageTests(PortalMixin, TestCase):
    def test_reference_page_lists_and_searches(self):
        self.client.force_login(make_login("admin", self.tenant))
        r = self.client.get("/codes/")
        for label in ("0x58 ESME_RTHROTTLED", "503 Service Unavailable", "17 USER_BUSY", "UNDELIV", "absentSubscriber"):
            self.assertContains(r, label)
        r = self.client.get("/codes/?q=busy")
        self.assertContains(r, "486 Busy Here")
        self.assertNotContains(r, "ESME_RTHROTTLED")
