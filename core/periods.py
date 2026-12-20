"""One period control for every page that shows figures for a time window.

Each page keeps its own quick choices (Today, Last 7 days...) and gets a "Custom" choice with a calendar.
The choice lives in the link (?period=custom&from=2026-03-01&to=2026-03-31) so a refresh or a shared link
shows the same thing. Custom days are whole days in the portal's time zone (the zone activated for the
request): 00:00 on the first day to the end of the last day, or to now if the last day is today.
"""
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta

from django.utils import timezone

CUSTOM = "custom"
# Longest custom range. A year covers every monthly/annual question and keeps the queries reasonable;
# detailed records are only kept 12 months by default anyway.
MAX_DAYS = 366


def _midnight(d, tz=None):
    return timezone.make_aware(datetime.combine(d, time.min), tz or timezone.get_current_timezone())


def parse_day(v):
    try:
        return date.fromisoformat((v or "").strip()[:10])
    except ValueError:
        return None


def range_label(a, b):
    """'3 Mar – 9 Mar 2026', '3 Mar 2026' or '28 Dec 2025 – 3 Jan 2026'."""
    if a == b:
        return f"{a.day} {a:%b %Y}"
    if a.year == b.year:
        return f"{a.day} {a:%b} – {b.day} {b:%b %Y}"
    return f"{a.day} {a:%b %Y} – {b.day} {b:%b %Y}"


@dataclass
class Period:
    key: str
    label: str
    start: datetime
    end: datetime
    presets: list
    param: str = "period"
    day_from: date | None = None
    day_to: date | None = None
    note: str = ""
    short: dict = field(default_factory=dict)

    @property
    def custom(self):
        return self.key == CUSTOM

    @property
    def days(self):
        """Length in days (a fraction for part days), never below one hour so per-day sums stay sane."""
        d = max((self.end - self.start).total_seconds(), 3600) / 86400
        return round(d) if abs(d - round(d)) < 1e-6 else round(d, 4)

    @property
    def hourly(self):
        """Short windows chart by hour, longer ones by day."""
        return self.end - self.start <= timedelta(days=1, hours=1)

    @property
    def prev(self):
        """The window of the same length just before, for 'compared with' figures."""
        return self.start - (self.end - self.start), self.start

    @property
    def lower_label(self):
        """For 'in the …' sentences: 'last 7 days', '3 Mar – 9 Mar 2026'."""
        return self.label if self.custom else self.label[:1].lower() + self.label[1:]

    def params(self):
        """The query parameters that select this period."""
        if self.custom:
            return {self.param: CUSTOM, "from": self.day_from.isoformat(), "to": self.day_to.isoformat()}
        return {self.param: self.key}

    def query(self):
        from urllib.parse import urlencode
        return urlencode(self.params())

    def record_query(self):
        """Carry the resolved window to records, including its precise inclusive end."""
        from urllib.parse import urlencode
        last = self.end - timedelta(microseconds=1) if self.end > self.start else self.end
        a, b = timezone.localtime(self.start), timezone.localtime(last)
        return urlencode({"date_range": f"{a:%Y-%m-%d %H:%M} - {b:%Y-%m-%d %H:%M}",
                          "range_start": a.isoformat(), "range_end": b.isoformat()})

    def cache_key(self):
        return f"{self.key}:{self.day_from}:{self.day_to}" if self.custom else self.key


def custom_bounds(day_from, day_to, now=None, tz=None):
    """(start, end, day_from, day_to, note) for a custom range, tidied: swapped if back to front, future
    days pulled back to today, and capped at MAX_DAYS (keeping the end the person picked)."""
    tz = tz or timezone.get_current_timezone()
    now = now or timezone.now()
    today = timezone.localtime(now, tz).date()
    note = ""
    if day_to is None:
        day_to = day_from
    if day_from > day_to:
        day_from, day_to = day_to, day_from
    if day_to > today:
        day_to = today
        note = "Days after today were left out."
    if day_from > day_to:
        day_from = day_to
    if (day_to - day_from).days + 1 > MAX_DAYS:
        day_from = day_to - timedelta(days=MAX_DAYS - 1)
        note = f"Custom ranges go up to {MAX_DAYS} days, so this starts on {day_from.day} {day_from:%b %Y}."
    start = _midnight(day_from, tz)
    end = min(_midnight(day_to + timedelta(days=1), tz), now) if day_to == today else _midnight(day_to + timedelta(days=1), tz)
    return start, end, day_from, day_to, note


def resolve(get, presets, default, bounds, param="period"):
    """The period a request asks for.

    presets: [(key, label)] quick choices; bounds(key) -> (start, end) for one of them.
    Anything unknown falls back to `default`, so an old or mistyped link still opens.
    """
    want = get.get(param)
    if want == CUSTOM:
        a, b = parse_day(get.get("from")), parse_day(get.get("to"))
        if a or b:
            start, end, a, b, note = custom_bounds(a or b, b or a)
            return Period(CUSTOM, range_label(a, b), start, end, presets, param, a, b, note)
    key = want if want in dict(presets) else default
    start, end = bounds(key)[:2]
    tz = timezone.get_current_timezone()
    a = timezone.localtime(start, tz).date()
    b = timezone.localtime(end - timedelta(microseconds=1), tz).date() if end > start else a
    return Period(key, dict(presets)[key], start, end, presets, param, a, b)


# Quick choices used by pages that count back from now (Margins, Client quality, an account's outbound page).
ROLLING = [("1", "Last 24 hours"), ("7", "Last 7 days"), ("30", "Last 30 days")]
ROLLING_SHORT = {"1": "24h", "7": "7 days", "30": "30 days"}


def rolling_bounds(key):
    now = timezone.now()
    return now - timedelta(days=int(key)), now


def rolling(get, default="7"):
    """?days=1|7|30 (the links these pages always used) or ?days=custom&from=…&to=…"""
    p = resolve(get, ROLLING, default, rolling_bounds, param="days")
    p.short = ROLLING_SHORT
    return p
