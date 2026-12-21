"""Synthetic call records for the refusal dashboard and its drill-down."""
from datetime import timedelta
from urllib.parse import urlencode

from django.core.management import call_command
from django.test import SimpleTestCase, TestCase
from django.utils import timezone

from core import attention
from core.models import Country, Currency
from crm.models import Account
from inventory.models import BillingGroup
from tests.base import PortalMixin, make_login
from voice.attention import refused_calls
from voice.billing import from_freeswitch_json
from voice.models import Call


class RefusalIngestTests(SimpleTestCase):
    def test_only_switch_response_marks_our_refusal(self):
        ours = from_freeswitch_json({"variables": {"switch_sip_code": "503", "sip_term_status": "480"}})
        theirs = from_freeswitch_json({"variables": {"sip_term_status": "503"}})
        self.assertEqual((ours["sip_code"], ours["refused_by_us"]), (503, True))
        self.assertEqual((theirs["sip_code"], theirs["refused_by_us"]), (503, False))


    def test_dialplan_refusal_marker_counts_as_ours(self):
        r = from_freeswitch_json({"variables": {"switch_refused": "Number isn't allocated", "switch_sip_code": "404"}})
        self.assertTrue(r["refused_by_us"])

    def test_last_clients_code_passed_on_is_not_our_refusal(self):
        # Carried-on call: the Supplier gets the last Client's own answer (#188/#291), not a refusal of ours.
        r = from_freeswitch_json({"variables": {"switch_sip_code": "486", "switch_onward_client": "7"}})
        self.assertFalse(r["refused_by_us"])

class RefusalAttentionTests(PortalMixin, TestCase):
    def setUp(self):
        call_command("seed_lookups", verbosity=0)
        self.owner = make_login("owner", self.tenant)
        self.sup = Account.objects.create(title="Example Supplier", is_supplier=True)
        self.cli = Account.objects.create(title="Example Client", is_client=True)
        self.other = Account.objects.create(title="Other Client", is_client=True)
        self.group = BillingGroup.objects.create(
            supplier=self.sup, title="Example voice group", routing_type="voice",
            country=Country.objects.get(name="United Kingdom"), currency=Currency.objects.get(code="GBP"))
        self.now = timezone.now()

    def calls(self, prefix, n=20, **fields):
        defaults = dict(tenant=self.tenant, billing_group=self.group, supplier=self.sup,
                        start_stamp=self.now - timedelta(hours=1), number_called="442079460000",
                        sip_code=503, refused_by_us=True)
        defaults.update(fields)
        Call.objects.bulk_create([Call(uuid=f"{prefix}-{i}", **defaults) for i in range(n)])

    def errors(self, user=None, voice=True):
        return attention._voice_errors(self.now - timedelta(days=1), self.now,
                                       self.now - timedelta(days=8), self.now - timedelta(days=1),
                                       user or self.owner) if voice else []

    def test_owned_refusals_show_and_drill_down(self):
        self.calls("refused")
        self.calls("sent-back", billing_group=None)
        self.calls("busy", sip_code=486)
        self.calls("client-no-answer", sip_code=480, refused_by_us=False, client=self.cli)
        items = self.errors()
        self.assertEqual(len(items), 1)
        self.assertIn("20 calls", items[0]["title"])
        self.assertEqual(refused_calls(Call.objects.all()).count(), 20)
        self.client.force_login(self.owner)
        response = self.client.get(items[0]["href"])
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["totals"]["calls"], 20)

    def test_drill_down_uses_half_open_window(self):
        start = self.now - timedelta(days=1)
        self.calls("start", n=1, start_stamp=start)
        self.calls("end", n=1, start_stamp=self.now)
        self.calls("inside", n=19)
        item = self.errors()[0]
        self.assertIn("20 calls", item["title"])
        self.client.force_login(self.owner)
        response = self.client.get(item["href"])
        self.assertEqual(response.context["totals"]["calls"], 20)

    def test_send_backs_busy_and_client_responses_do_not_alert(self):
        self.calls("sent-back", billing_group=None)
        self.calls("busy", sip_code=486)
        self.calls("no-answer", sip_code=480, refused_by_us=False, client=self.cli)
        self.assertEqual(self.errors(), [])

    def test_legacy_fallback_and_carried_calls(self):
        self.calls("old", refused_by_us=None)
        self.calls("old-client", refused_by_us=None, client=self.cli)
        self.calls("old-404", refused_by_us=None, sip_code=404)
        self.calls("carried", n=3, billing_group=None, service="Carried on",
                   refused_by_us=False, client=self.cli, hangup_cause="SERVICE_UNAVAILABLE")
        self.calls("carried-busy", n=2, billing_group=None, service="Carried on",
                   refused_by_us=False, client=self.cli, sip_code=486, hangup_cause="USER_BUSY")
        self.assertEqual(refused_calls(Call.objects.all()).count(), 23)

    def test_client_drill_down_and_counts_are_scoped(self):
        self.calls("mine", client=self.cli)
        self.calls("other", client=self.other)
        login = make_login("client", self.tenant, role="client", account=self.cli)
        self.assertIn("20 calls", self.errors(login)[0]["title"])
        self.client.force_login(login)
        query = urlencode({"refused": "1", "range_start": (self.now - timedelta(days=1)).isoformat(),
                           "range_end": self.now.isoformat(), "client": self.other.pk})
        response = self.client.get("/voice/cdrs/?" + query)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["totals"]["calls"], 0)

    def test_voice_permission_required(self):
        self.calls("refused")
        see = {"customers": False, "sms": False, "wholesale": False, "voice": False, "money": False}
        self.assertFalse(any(i["kind"] == "error" for i in attention.items(self.owner, see, now=self.now)))
