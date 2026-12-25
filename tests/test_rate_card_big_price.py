"""#381: a rate card price too big to store is a row problem, not a 500. #388: same for one too small."""
from decimal import Decimal

from django.test import TestCase, override_settings
from django.utils import timezone

from inventory import ratecards as rc
from inventory.models import RateCardLine
from tests.base import PortalMixin
from tests import test_rate_cards as cards


@override_settings(INGEST_TOKEN="t0k")
class BigPrice(PortalMixin, TestCase):
    setUp = cards.RateCardTests.setUp  # same portal, MMD Supplier and Egypt as the rate card tests

    def test_upload_lists_too_big_prices_and_saves_nothing_from_them(self):
        for val in ("123456", "1e30", 1e30, "100000"):
            rows = [["Country", "Currency ", "Payout"], ["Serbia", "EUR", val], ["Egypt", "EUR", "0.03"]]
            r = self.client.post(self.url, {"action": "upload", "side": "in", "file": cards.xlsx(rows)}, follow=True)
            self.assertEqual(r.status_code, 200, val)
            self.assertContains(r, "too big")
            self.assertFalse(RateCardLine.objects.filter(rate__gte=Decimal("100000")).exists())

    def test_largest_storable_price_still_reads(self):
        self.assertEqual(rc.parse_rate("99999.99999"), Decimal("99999.99999"))

    def test_inline_save_refuses_too_big_price(self):
        rc.add_full_stream(self.mmd, self.egypt, Decimal("0.03"), timezone.now())
        d = rc.draft_for(self.mmd, rc.IN)
        line = d.lines.get()
        r = self.client.post(self.url, {"action": "save", "side": "in", f"rate_{line.pk}": "1e30"}, follow=True)
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "too big")
        line.refresh_from_db()
        self.assertEqual(line.rate, Decimal("0.03"))

    def test_tiny_price_is_refused_not_stored_as_zero(self):
        with self.assertRaises(ValueError):
            rc.parse_rate("0.000004")
        self.assertEqual(rc.parse_rate("0"), Decimal("0"))
        self.assertEqual(rc.parse_rate("0.000126"), Decimal("0.00013"))
        rows = [["Country", "Currency ", "Payout"], ["Serbia", "EUR", "0.000004"], ["Egypt", "EUR", "0.03"]]
        r = self.client.post(self.url, {"action": "upload", "side": "in", "file": cards.xlsx(rows)}, follow=True)
        self.assertContains(r, "smallest price")
        self.assertFalse(RateCardLine.objects.filter(rate=0).exists())
