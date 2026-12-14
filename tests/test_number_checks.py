"""Adding numbers follows the same rules however it happens (Numbers page, Import): a number another
portal already holds is reported, never a crash, and numbers that don't fit the billing group's country
or the supplier's prefixes are flagged."""
from django.test import TestCase

from core import tenancy
from crm.models import Prefix
from inventory import services
from inventory.models import Number
from tests.test_portals import Base


class OtherPortalsNumbers(Base):
    def test_service_reports_numbers_held_by_another_portal(self):
        with tenancy.use_tenant(self.a):
            res = services.add_numbers(self.wa["group"], ["447700900200", "447700900999"])
        self.assertEqual(res.created, ["447700900999"])
        self.assertEqual(res.taken, ["447700900200"])
        with tenancy.use_tenant(self.b):
            self.assertEqual(Number.objects.get(number="447700900200").billing_group, self.wb["group"])

    def test_numbers_page_says_taken_instead_of_crashing(self):
        self.client.force_login(self.owner_a)
        r = self.client.post("/numbers/add/", {"billing_group": self.wa["group"].pk, "mode": "list",
                                                "numbers": "447700900200\n447700900998"}, follow=True)
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Added 1 number")
        self.assertContains(r, "already held by another company")
        self.assertNotContains(r, "Bravo")  # never say who holds it


class SameChecksEverywhere(Base):
    def test_mismatches(self):
        with tenancy.use_tenant(self.a):
            Prefix.objects.create(account=self.wa["sup"], prefix="447700")
            m = services.number_mismatches(self.wa["group"], ["447700900111", "447800900111", "33612345678"])
        self.assertEqual(m.other_country, ["33612345678"])
        self.assertEqual(m.outside_prefixes, ["447800900111", "33612345678"])


class ImportFlagsMismatches(TestCase):
    def test_import_notes_numbers_from_another_country(self):
        from django.core.management import call_command

        from imports.models import ImportBatch
        from tests.base import make_login, make_portal
        from tests.test_imports import xlsx
        from django.core.files.uploadedfile import SimpleUploadedFile
        call_command("seed_lookups", verbosity=0)
        t = make_portal("Solo")
        owner = make_login("solo", t)
        self.client.force_login(owner)
        data = xlsx({"Customers": [["Company", "Account Type"], ["Big Carrier", "Supplier"]],
                     "Ranges": [["Vendor", "Range Name", "Country", "Rate", "Payout"],
                                ["Big Carrier", "UK Mobile 1", "GB", "0.005", "0.003"]],
                     "DIDs": [["MSISDN", "Range"], ["447700900501", "UK Mobile 1"], ["33612345678", "UK Mobile 1"]]})
        self.client.post("/import/", {"file": SimpleUploadedFile("x.xlsx", data), "existing": "skip",
                                      "connections": "off"})
        with tenancy.use_tenant(t):
            batch = ImportBatch.objects.latest("pk")
        self.assertEqual(batch.report["problem_total"], 0, batch.report["problems"])
        self.assertTrue(any("don't start with +44" in n for n in batch.report["notes"]), batch.report["notes"])
