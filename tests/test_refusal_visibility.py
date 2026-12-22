"""Refusal alerts and call records must respect portal and login boundaries."""
from datetime import timedelta
from urllib.parse import urlencode

from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from core import attention
from core.access import can
from core.models import Country, Currency, SECTION_KEYS
from core.tenancy import use_tenant
from crm.models import Account
from inventory.models import BillingGroup
from tests.base import PortalMixin, make_login, make_portal
from voice.models import Call


class RefusalVisibilityTests(PortalMixin, TestCase):
    def setUp(self):
        call_command("seed_lookups", verbosity=0)
        self.now = timezone.now()
        self.owner = make_login("owner", self.tenant)
        self.supplier = Account.objects.create(title="Example Supplier", is_supplier=True)
        self.client_a = Account.objects.create(title="Example Client A", is_client=True)
        self.client_b = Account.objects.create(title="Example Client B", is_client=True)
        self.group = self.group_for(self.supplier)

    def group_for(self, supplier):
        return BillingGroup.objects.create(
            supplier=supplier, title="Example voice group", routing_type="voice",
            country=Country.objects.get(name="United Kingdom"), currency=Currency.objects.get(code="GBP"))

    def refusals(self, prefix, group, supplier, tenant, n, client=None):
        Call.objects.bulk_create([
            Call(tenant=tenant, uuid=f"{prefix}-{i}", start_stamp=self.now - timedelta(hours=1),
                 number_called="447700900000", billing_group=group, supplier=supplier, client=client,
                 sip_code=503, refused_by_us=True) for i in range(n)])

    def items(self, user):
        return attention.items(user, {k: can(user, k) for k in SECTION_KEYS}, now=self.now)

    def voice_errors(self, user):
        return [i for i in self.items(user) if i["kind"] == "error" and "calls we refused" in i["title"]]

    def cdr_query(self):
        return "/voice/cdrs/?" + urlencode({
            "refused": "1", "range_start": (self.now - timedelta(days=1)).isoformat(),
            "range_end": self.now.isoformat()})

    def test_other_portal_refusals_do_not_appear(self):
        other = make_portal("Other portal")
        with use_tenant(other):
            supplier = Account.objects.create(title="Other Supplier", is_supplier=True)
            group = self.group_for(supplier)
            self.refusals("other", group, supplier, other, 20)
        self.assertEqual(self.voice_errors(self.owner), [])
        self.client.force_login(self.owner)
        response = self.client.get(self.cdr_query())
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["totals"]["calls"], 0)

    def test_client_counts_and_records_only_its_own_calls(self):
        self.refusals("a", self.group, self.supplier, self.tenant, 12, self.client_a)
        self.refusals("b", self.group, self.supplier, self.tenant, 20, self.client_b)
        login = make_login("client-a", self.tenant, role="client", account=self.client_a)
        start = self.now - timedelta(days=1)
        items = attention._voice_errors(start, self.now, start - timedelta(days=7), start, login)
        self.assertEqual(len(items), 1)
        self.assertIn("12 calls", items[0]["title"])
        # Exercise the full attention dispatcher with a voice-visible Client.
        visible = {"voice": True, "sms": False, "wholesale": False, "customers": False, "money": False}
        alerts = [i for i in attention.items(login, visible, now=self.now)
                  if i["kind"] == "error" and "calls we refused" in i["title"]]
        self.assertEqual(len(alerts), 1)
        self.assertIn("12 calls", alerts[0]["title"])
        self.assertEqual(alerts[0]["href"], items[0]["href"])
        self.client.force_login(login)
        response = self.client.get(items[0]["href"])
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["totals"]["calls"], 12)
        response = self.client.get(self.cdr_query() + f"&client={self.client_b.pk}")
        self.assertEqual(response.context["totals"]["calls"], 0)

    def test_member_without_voice_cannot_see_alert_or_records(self):
        self.refusals("a", self.group, self.supplier, self.tenant, 20)
        member = make_login("sms-member", self.tenant, role="member", sections=["sms"])
        self.assertFalse(can(member, "voice"))
        self.assertEqual(self.voice_errors(member), [])
        self.client.force_login(member)
        self.assertEqual(self.client.get(self.cdr_query()).status_code, 403)
