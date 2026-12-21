"""Call records show different Client billing time without changing billing."""
import csv
from io import StringIO

from django.test import TestCase, tag
from django.utils import timezone

from tests.base import PortalMixin, make_login
from voice.models import Call


class ClientBilledSecondsTests(PortalMixin, TestCase):
    def setUp(self):
        self.client.force_login(make_login("seconds-owner", self.tenant))
        for uuid, out in (("different", 120), ("same", None)):
            Call.objects.create(uuid=uuid, start_stamp=timezone.now(), number_called="442079460100",
                                billable_seconds=61, billable_seconds_out=out)

    def test_page_and_csv_show_only_different_client_seconds(self):
        page = self.client.get("/voice/cdrs/")
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "61s (Client: 120s)", count=1)
        self.assertContains(page, "61s</td>", count=1)
        response = self.client.get("/voice/cdrs/", {"export": "csv"})
        self.assertEqual(response.status_code, 200)
        rows = list(csv.DictReader(StringIO(b"".join(response.streaming_content).decode())))
        self.assertEqual(len(rows), 2)
        self.assertCountEqual([row["Client billed seconds"] for row in rows], ["120", ""])
        self.assertEqual([row["billable_seconds"] for row in rows], ["61", "61"])

    @tag("crawl")
    def test_call_records_explain_client_seconds(self):
        page = self.client.get("/voice/cdrs/")
        self.assertContains(page, "Client billed seconds")
        self.assertContains(page, "the Client value appears beside Billable and in the CSV export")
        self.assertContains(page, "Seconds billed to the Supplier.")
