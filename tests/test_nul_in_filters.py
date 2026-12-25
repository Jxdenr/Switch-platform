"""#386: a NUL in any records filter (not just the search box) must not crash the page."""
from django.test import TestCase

from tests.base import PortalMixin, make_login

PAGES = {"/sms/records/": ("status", "code", "destination", "source"),
         "/sms/stats/": ("status", "code", "destination", "source"),
         "/wholesale/messages/": ("status", "code", "destination", "source"),
         "/wholesale/replies/": ("source",)}


class NulInFilters(PortalMixin, TestCase):
    def setUp(self):
        self.client.force_login(make_login("admin", self.tenant))

    def test_nul_in_any_filter_loads_the_page(self):
        for url, params in PAGES.items():
            self.assertEqual(self.client.get(url).status_code, 200, url)
            for p in params:
                self.assertEqual(self.client.get(url, {p: "44\x0077"}).status_code, 200, f"{url}?{p}")
