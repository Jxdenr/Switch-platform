"""Custom date ranges: one period control (quick choices + a calendar) on every page with a time span.
The range lives in the link, uses the portal's time zone, is tidied (swapped, no future, capped at a year),
and the pages only count what falls inside it."""
from datetime import date, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from django.core.cache import cache
from django.http import QueryDict
from django.test import TestCase
from django.utils import timezone

from core import periods
from core.dashboard import by_week, chart, get_period
from core.models import ActivityLog
from tests.base import PortalMixin, make_login
from tests.test_profit import sent
from tests.test_wholesale import world
from wholesale import profit


def q(s):
    return QueryDict(s)


class ResolveTests(TestCase):
    def test_quick_choice_and_fallback(self):
        p = get_period(q("period=30d"))
        self.assertEqual((p.key, p.label, p.custom), ("30d", "Last 30 days", False))
        self.assertEqual(get_period(q("period=nonsense")).key, "7d")
        self.assertEqual(get_period(q("period=custom")).key, "7d")  # custom with no dates: default
        self.assertEqual(p.query(), "period=30d")

    def test_custom_range_is_whole_days_in_portal_zone(self):
        tz = ZoneInfo("America/New_York")
        with timezone.override(tz):
            p = get_period(q("period=custom&from=2026-03-01&to=2026-03-31"))
        self.assertTrue(p.custom)
        self.assertEqual(p.label, "1 Mar – 31 Mar 2026")
        self.assertEqual(p.start, datetime(2026, 3, 1, tzinfo=tz))
        self.assertEqual(p.end, datetime(2026, 4, 1, tzinfo=tz))
        self.assertEqual(p.params(), {"period": "custom", "from": "2026-03-01", "to": "2026-03-31"})
        self.assertEqual(p.prev, (p.start - (p.end - p.start), p.start))
        self.assertFalse(p.hourly)

    def test_one_day_charts_by_hour_and_back_to_front_is_swapped(self):
        p = get_period(q("period=custom&from=2026-03-05&to=2026-03-05"))
        self.assertTrue(p.hourly)
        self.assertEqual(p.label, "5 Mar 2026")
        p = get_period(q("period=custom&from=2026-03-09&to=2026-03-03"))
        self.assertEqual((p.day_from, p.day_to), (date(2026, 3, 3), date(2026, 3, 9)))

    def test_future_days_dropped_and_year_cap(self):
        today = timezone.localdate()
        p = get_period(q(f"period=custom&from={today - timedelta(days=2)}&to={today + timedelta(days=30)}"))
        self.assertEqual(p.day_to, today)
        self.assertLessEqual(p.end, timezone.now())
        self.assertIn("after today", p.note)
        p = get_period(q("period=custom&from=2020-01-01&to=2026-01-31"))
        self.assertEqual((p.day_to - p.day_from).days + 1, periods.MAX_DAYS)
        self.assertEqual(p.day_to, date(2026, 1, 31))
        self.assertIn("366 days", p.note)

    def test_rolling_pages_keep_their_days_links(self):
        p = periods.rolling(q("days=30"))
        self.assertEqual((p.key, p.days, p.param), ("30", 30, "days"))
        self.assertEqual(periods.rolling(q("days=99")).key, "7")
        c = periods.rolling(q("days=custom&from=2026-02-01&to=2026-02-28"))
        self.assertEqual((c.custom, c.days), (True, 28))

    def test_long_charts_fold_into_weeks(self):
        days = [(date(2026, 1, 1) + timedelta(days=i), Decimal(1), Decimal(0)) for i in range(120)]
        c = chart(days)
        self.assertEqual(c["unit"], "week")
        self.assertEqual(len(c["points"]), 18)
        self.assertEqual(by_week(days)[0][1], Decimal(7))
        self.assertEqual(chart(days[:30])["unit"], "day")


class PagesTests(PortalMixin, TestCase):
    def setUp(self):
        cache.clear()
        world(self)
        self.owner = make_login("boss", self.tenant)
        self.client.force_login(self.owner)
        # 100 messages 2 hours ago, 40 messages 20 days ago
        sent(self.cust_acc, self.v2, self.uk, 100, "0.030", "0.020")
        sent(self.cust_acc, self.v2, self.uk, 40, "0.030", "0.020", ago=timedelta(days=20))

    def _range(self, a, b):
        return f"from={a.isoformat()}&to={b.isoformat()}"

    def test_margins_custom_range_counts_only_those_days(self):
        today = timezone.localdate()
        old = today - timedelta(days=20)
        self.assertEqual(profit.summary(30)["total"]["messages"], 140)
        r = self.client.get(f"/wholesale/profit/?days=custom&{self._range(old - timedelta(days=1), old + timedelta(days=1))}")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.context["d"]["total"]["messages"], 40)
        self.assertContains(r, 'name="from"')
        self.assertContains(r, "data-periodpick")
        # The what-if keeps the custom range in its links and form.
        r = self.client.get(f"/wholesale/profit/?days=custom&{self._range(old, today)}"
                            f"&supplier={self.cust_acc.pk}&country={self.uk.pk}")
        self.assertEqual(r.context["whatif"]["messages"], 140)
        self.assertContains(r, f'value="{old.isoformat()}"')
        # Old links still work.
        self.assertEqual(self.client.get("/wholesale/profit/?days=1").context["d"]["total"]["messages"], 100)

    def test_quality_and_account_page(self):
        today = timezone.localdate()
        old = today - timedelta(days=20)
        r = self.client.get(f"/wholesale/quality/?days=custom&{self._range(old, old)}")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(sum(x["sent"] for x in r.context["rows"]), 40)
        r = self.client.get(f"/wholesale/accounts/{self.cust_acc.pk}/?days=custom&{self._range(old, old)}")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.context["sent30"]["n"], 40)
        self.assertContains(r, "Margin, " + r.context["per"].label)
        self.assertEqual(self.client.get(f"/wholesale/accounts/{self.cust_acc.pk}/").context["sent30"]["n"], 140)

    def test_dashboard_record_links_preserve_resolved_bounds(self):
        from urllib.parse import urlsplit
        from sms.models import Message
        from sms.views import _date_range

        now = timezone.now()
        for ago in (timedelta(hours=2), timedelta(days=20), timedelta(days=40)):
            Message.objects.create(received_at=now - ago, source="Test", destination="12345", status=Message.FAILED)
        old = timezone.localdate() - timedelta(days=20)
        for query in ("period=30d&channel=sms", f"period=custom&from={old}&to={old}&channel=sms"):
            response = self.client.get("/?" + query)
            per = response.context["per"]
            link = "/sms/records/?status=failed&" + per.record_query()
            self.assertContains(response, link.replace("&", "&amp;"), html=False)
            start, end = _date_range(QueryDict(urlsplit(link).query))
            self.assertEqual(start, per.start)
            self.assertEqual(end, per.end - timedelta(microseconds=1))
            records = self.client.get(link)
            self.assertEqual(records.context["totals"]["n"], response.context["dl"]["sms_failed"])

    def test_dashboard_custom_range_keeps_other_filters(self):
        r = self.client.get("/?period=custom&from=2026-03-01&to=2026-03-31&channel=sms")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "1 Mar – 31 Mar 2026")
        # The custom form carries the other filters along (channel) as hidden fields.
        self.assertContains(r, '<input type="hidden" name="channel" value="sms">', html=False)
        # Quick choices keep the channel and drop the custom days.
        self.assertContains(r, "?channel=sms&amp;period=30d")

    def test_activity_log_custom_dates(self):
        ActivityLog.objects.create(tenant=self.tenant, user=self.owner, action="crm.account.update", target="Old one")
        ActivityLog.objects.filter(target="Old one").update(at=timezone.now() - timedelta(days=40))
        ActivityLog.objects.create(tenant=self.tenant, user=self.owner, action="crm.account.update", target="New one")
        old = timezone.localdate() - timedelta(days=40)
        r = self.client.get(f"/settings/activity/?days=custom&{self._range(old, old)}")
        self.assertContains(r, "Old one")
        self.assertNotContains(r, "New one")
        self.assertNotContains(self.client.get("/settings/activity/?days=30"), "Old one")
