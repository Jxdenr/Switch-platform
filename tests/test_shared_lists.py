"""Shared lists (countries, currencies, payment terms, networks) are changed by the platform admin only."""
from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import TestCase

from core import totp
from core.models import Currency, PaymentTerms
from tests.base import PortalMixin, make_login
from wholesale.models import NetworkPrefix


class SharedLists(PortalMixin, TestCase):
    def setUp(self):
        call_command("seed_lookups", verbosity=0)
        admin = User.objects.create_superuser("platform", "p@example.com", "a-long-platform-pass")
        p = admin.profile
        p.totp_secret, p.totp_enabled = totp.new_secret(), True
        p.save()
        self.admin = admin

    def test_portal_owner_cannot_open_it(self):
        self.client.force_login(make_login("owner", self.tenant))
        self.assertEqual(self.client.get("/platform/lists/").status_code, 403)

    def test_admin_adds_currency_terms_and_networks(self):
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get("/platform/lists/").status_code, 200)
        Currency.objects.filter(code="KES").delete()
        self.client.post("/platform/lists/", {"what": "currency", "code": "kes", "name": "Kenyan Shilling",
                                              "symbol": "KSh"})
        self.assertTrue(Currency.objects.filter(code="KES", symbol="KSh").exists())

        self.client.post("/platform/lists/", {"what": "terms", "title": "14/14", "cycle": "weekly", "interval_2": 14})
        t = PaymentTerms.objects.get(title="14/14")
        self.assertEqual((t.cycle, t.interval_2), ("weekly", 14))
        self.client.post(f"/platform/lists/?terms={t.pk}", {"what": "terms", "title": "14/14", "cycle": "monthly",
                                                            "interval_2": 21})
        t.refresh_from_db()
        self.assertEqual((t.cycle, t.interval_2), ("monthly", 21))

        self.client.post("/platform/lists/", {"what": "networks", "csv": SimpleUploadedFile(
            "n.csv", b"country,network,mcc,mnc,prefix\nUnited Kingdom,EE,234,30,447400 447401\n")})
        self.assertEqual(NetworkPrefix.objects.filter(network__mnc="30").count(), 2)

    def test_short_terms_are_weekly(self):
        self.assertEqual(PaymentTerms.objects.get(title="7/7/7").cycle, "weekly")
        self.assertEqual(PaymentTerms.objects.get(title="30/45").cycle, "monthly")
