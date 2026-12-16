"""Money wave chart (smooth Money in / Money out curves, margin band) and the volume donut on the dashboard."""
from datetime import date, timedelta
from decimal import Decimal

from django.core.management import call_command
from django.test import TestCase

from core.dashboard import _smooth, chart
from tests.base import PortalMixin, make_login


class WaveGeometry(TestCase):
    def days(self, n, vals=None):
        vals = vals or [(Decimal(i % 5 + 1), Decimal(i % 3)) for i in range(n)]
        return [(date(2026, 1, 1) + timedelta(days=i), a, b) for i, (a, b) in enumerate(vals)]

    def test_paths_and_points(self):
        c = chart(self.days(30))
        self.assertTrue(c["line_in"].startswith("M") and "C" in c["line_in"])
        self.assertTrue(c["area_in"].endswith("Z") and c["band"].endswith("Z"))
        self.assertEqual(len(c["points"]), 30)
        self.assertEqual(c["points"][0]["x"], c["pad_l"])
        self.assertEqual(c["points"][-1]["x"], c["right"])
        self.assertTrue(c["points"][0]["show_label"])

    def test_curve_never_dips_below_the_baseline(self):
        # A spike between zeros: a plain spline would swing below zero, the monotone one must not.
        c = chart(self.days(5, [(Decimal(0), Decimal(0)), (Decimal(0), Decimal(0)), (Decimal(9), Decimal(1)),
                                (Decimal(0), Decimal(0)), (Decimal(0), Decimal(0))]))
        ys = [float(t.split(",")[1]) for seg in c["line_in"][1:].split("C") for t in seg.split()]
        self.assertLessEqual(max(ys), c["base"] + 0.05)

    def test_one_point_and_weekly_fold(self):
        one = chart(self.days(1))
        self.assertTrue(one["single"])
        self.assertEqual(_smooth([(10, 20)]), "M10.0,20.0")
        self.assertEqual(chart(self.days(120))["unit"], "week")


class DashboardWave(PortalMixin, TestCase):
    def setUp(self):
        call_command("seed_lookups", verbosity=0)
        self.client.force_login(make_login("owner", self.tenant))

    def test_dashboard_has_no_bar_chart_and_has_donut_switch(self):
        html = self.client.get("/?period=30d").content.decode()
        self.assertIn("No money to show yet", html)  # an empty portal gets a message, not a blank box
        self.assertNotIn('rx="4" class="in"', html)
        self.assertIn("data-donut", html)
        self.assertIn('data-show="client"', html)
        self.assertIn("js/charts.js", html)
        self.assertIn("Money in", html)
        self.assertNotIn("{#", html)


class PartialToday(TestCase):
    def test_today_is_drawn_dashed(self):
        from django.utils import timezone
        today = timezone.localdate()
        pts = [(today - timedelta(days=4 - i), Decimal(3), Decimal(1)) for i in range(5)]
        c = chart(pts)
        self.assertTrue(c["partial"])
        self.assertTrue(c["tail_in"].startswith("M") and c["tail_in"].count("C") == 1)
        self.assertEqual(c["line_in"].count("C"), 3)
        self.assertIn("so far", c["points"][-1]["tip"])
        self.assertFalse(chart([(d - timedelta(days=10), a, b) for d, a, b in pts])["partial"])


class EmptyChart(TestCase):
    def test_no_money_gives_empty_flag(self):
        pts = [(date(2026, 1, 1) + timedelta(days=i), Decimal(0), Decimal(0)) for i in range(7)]
        self.assertTrue(chart(pts)["empty"])
        pts[2] = (pts[2][0], Decimal("0.01"), Decimal(0))
        self.assertFalse(chart(pts)["empty"])
