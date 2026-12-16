"""Sidebar menu: sections fold away (static/css/nav.css, templates/partials/nav_state.js) and the highlight
always matches the page you're on."""
import re

from django.core.management import call_command
from django.test import TestCase

from core.context import NAV
from tests.base import PortalMixin, make_login


class SidebarHighlight(PortalMixin, TestCase):
    def setUp(self):
        call_command("seed_lookups", verbosity=0)
        self.client.force_login(make_login("owner", self.tenant))

    def on(self, url):
        html = self.client.get(url).content.decode()
        return re.findall(r'class="navlink on"[^>]*><svg[^>]*>.*?</svg><span>([^<]+)</span>', html)

    def test_add_numbers_highlights_add_numbers(self):
        self.assertEqual(self.on("/numbers/add/"), ["Add numbers"])
        self.assertEqual(self.on("/numbers/"), ["Numbers"])

    def test_every_menu_page_highlights_itself_only(self):
        for _, items in NAV:
            for key, label, url, *_ in items:
                r = self.client.get(url)
                if r.status_code != 200 or f'href="{url}"'.encode() not in r.content:
                    continue  # not in this login's menu
                self.assertEqual(self.on(url), [label], url)

    def test_sections_are_fold_buttons(self):
        html = self.client.get("/").content.decode()
        heads = re.findall(r'<button type="button" class="navhead" aria-expanded="true" aria-controls="(ng-[a-z-]+)"', html)
        self.assertIn("ng-numbers", heads)
        for h in heads:
            self.assertIn(f'id="{h}"', html)
        self.assertIn("css/nav.css", html)
        self.assertIn("localStorage", html)  # remembers open sections
