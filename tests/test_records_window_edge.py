"""Records' default "last 24 hours" window must include something saved in the last second of this minute."""
from datetime import datetime, timedelta, timezone as dt_tz
from unittest import mock

from django.http import QueryDict
from django.test import SimpleTestCase

from sms import views


class WindowEdge(SimpleTestCase):
    def test_default_window_keeps_the_last_second_of_the_minute(self):
        now = datetime(2026, 12, 25, 9, 41, 59, 600000, tzinfo=dt_tz.utc)
        with mock.patch("sms.views.timezone.localtime", return_value=now):
            start, end = views._date_range(QueryDict(""))
        self.assertGreaterEqual(end, now)
        self.assertEqual(end - start, timedelta(days=1, seconds=59, microseconds=999999))

    def test_picked_range_includes_its_last_minute_whole(self):
        start, end = views._date_range(QueryDict("date_range=2026-12-25 09:00 - 2026-12-25 09:41"))
        self.assertEqual((end.second, end.microsecond), (59, 999999))
