"""The look (static/css/theme.css): loaded on every page, Midnight can be picked and saved, and the
dashboard chart carries the gradients its bars point to."""
from pathlib import Path

from django.conf import settings
from django.core.management import call_command
from django.test import TestCase

from tests.base import PortalMixin, make_login

CSS = (Path(settings.BASE_DIR) / "static/css/theme.css").read_text()


class Theme(PortalMixin, TestCase):
    def setUp(self):
        call_command("seed_lookups", verbosity=0)
        self.user = make_login("owner", self.tenant)
        self.client.force_login(self.user)

    def test_theme_loaded_and_midnight_offered(self):
        html = self.client.get("/").content.decode()
        self.assertIn("css/theme.css", html)
        self.assertIn('value="midnight"', html)

    def test_midnight_can_be_saved(self):
        self.client.post("/ui/", {"colourway": "midnight", "back": "/"})
        self.user.profile.refresh_from_db()
        self.assertEqual(self.user.profile.colourway, "midnight")

    def test_unknown_colourway_ignored(self):
        self.client.post("/ui/", {"colourway": "rainbow", "back": "/"})
        self.user.profile.refresh_from_db()
        self.assertNotEqual(self.user.profile.colourway, "rainbow")

    def test_midnight_has_its_own_palette_and_explanation(self):
        self.assertIn(':root[data-cw="midnight"]', CSS)
        from core import help as h
        self.assertIn("midnight", str(h.__dict__))

    def test_chart_gradients_defined(self):
        self.assertIn("url(#g-in)", CSS)
        tpl = (Path(settings.BASE_DIR) / "templates/partials/wave_chart.html").read_text()
        self.assertIn('id="g-in"', tpl)
        self.assertIn('id="g-m"', tpl)

    def test_tile_tops_blend(self):
        self.assertIn("--tile:", CSS)


class GraphiteMist(PortalMixin, TestCase):
    """Graphite Mist: saved as "mist", drawn with Midnight's layout plus its own colours."""
    def setUp(self):
        call_command("seed_lookups", verbosity=0)
        self.user = make_login("owner", self.tenant)
        self.client.force_login(self.user)

    def test_offered_saved_and_uses_midnight_layout(self):
        self.assertIn('value="mist"', self.client.get("/").content.decode())
        self.client.post("/ui/", {"colourway": "mist", "back": "/"})
        self.user.profile.refresh_from_db()
        self.assertEqual(self.user.profile.colourway, "mist")
        self.client.cookies.pop("cw", None)  # the test client keeps the deleted cookie as ""; a browser drops it
        html = self.client.get("/").content.decode()
        self.assertIn('data-cw="midnight" data-tone="mist"', html)

    def test_palette_and_explanation(self):
        self.assertIn(':root[data-cw="midnight"][data-tone="mist"]', CSS)
        self.assertIn("#CCDCEF", CSS)
        from core import help as h
        self.assertIn("Mist Blue", str(h.__dict__))
