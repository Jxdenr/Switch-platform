"""Portal motion (static/css/motion.css, static/js/motion.js): loaded on every page, safe for page transitions,
and kept to cheap, subtle effects that switch off for people who ask for reduced motion."""
import re
from pathlib import Path

from django.conf import settings
from django.core.management import call_command
from django.test import TestCase

from tests.base import PortalMixin, make_login

ROOT = Path(settings.BASE_DIR)
CSS = (ROOT / "static/css/motion.css").read_text()
JS = (ROOT / "static/js/motion.js").read_text()


class MotionLoaded(PortalMixin, TestCase):
    def setUp(self):
        call_command("seed_lookups", verbosity=0)
        self.client.force_login(make_login("owner", self.tenant))

    def test_portal_pages_load_motion(self):
        for url in ["/", "/sms/records/", "/clients/", "/numbers/"]:
            html = self.client.get(url).content.decode()
            self.assertIn("css/motion.css", html, url)
            self.assertIn("js/motion.js", html, url)

    def test_sign_in_page_loads_motion(self):
        self.client.logout()
        html = self.client.get("/login/").content.decode()
        self.assertIn("css/motion.css", html)
        self.assertIn("js/motion.js", html)


class MotionRules(TestCase):
    def test_one_tab_bar_per_page(self):
        # The selected tab glides between pages via view-transition-name; two on one page would cancel the transition.
        for t in (ROOT / "templates").rglob("*.html"):
            self.assertLessEqual(len(re.findall(r'class="tabs[" ]', t.read_text())), 1, t)

    def test_reduced_motion_respected(self):
        self.assertIn("prefers-reduced-motion:reduce", CSS)
        self.assertIn("prefers-reduced-motion: reduce", JS)

    def test_only_cheap_properties_animate(self):
        # No catch-all transitions and no animating of size or position properties (they stutter on big tables).
        self.assertNotRegex(CSS, r"transition:\s*all")
        for prop in ("width", "height", "top", "left", "margin"):
            self.assertNotRegex(CSS, rf"transition:[^;}}]*\b{prop}\b", prop)
        self.assertNotIn("tbody tr{animation", CSS.replace(" ", ""))  # whole-table row animations stay off

    def test_downloads_do_not_trigger_loading_state(self):
        self.assertIn("export|format", JS)

    def test_control_hover_feedback(self):
        for selector in (".btn.primary:hover", ".seg a:hover", ".seg button:hover",
                         ".seg-radio label:hover input:not(:checked)+span", ".pagehelp>summary:hover"):
            self.assertIn(selector, CSS)
        self.assertIn(".seg a:active", CSS)

    def test_checked_segment_keeps_its_selected_colours_on_hover(self):
        self.assertNotIn(".seg-radio label:hover span", CSS)
        self.assertIn(".seg-radio label:hover input:not(:checked)+span", CSS)

    def test_small_controls_have_room_to_hit(self):
        app = (ROOT / "static/css/app.css").read_text()
        chat = (ROOT / "static/css/askbox.css").read_text()
        self.assertRegex(app, r"\.tip::before\{[^}]*inset:-[1-9]\d*px")
        small = re.search(r"\.btn\.sm\{[^}]*min-height:(\d+)px", app)
        self.assertIsNotNone(small)
        self.assertGreaterEqual(int(small.group(1)), 28)
        days = re.search(r"\.pp-grid button\{[^}]*min-height:(\d+)px", app)
        self.assertIsNotNone(days)
        self.assertGreaterEqual(int(days.group(1)), 32)
        self.assertIn(".askbox-icon{min-width:32px;min-height:32px}", chat)

    def test_frequent_page_transition_is_short(self):
        enter = re.search(r"::view-transition-new\(page\)\{animation:vt-in (\d+)ms", CSS)
        self.assertIsNotNone(enter)
        self.assertLessEqual(int(enter.group(1)), 200)
        self.assertIn("@keyframes vt-in{from{opacity:0;transform:translateY(4px)}}", CSS)

    def test_shared_row_titles_are_unique(self):
        for name in ("crm/_account_head.html", "crm/panel_view.html"):
            template = (ROOT / "templates" / name).read_text()
            self.assertEqual(template.count('class="picked-title"'), 1, name)
        self.assertIn("::view-transition-group(picked)", CSS)
        self.assertIn("html.picked-arrival .picked-title", CSS)

    def test_copy_buttons_use_shared_handler(self):
        for template in (ROOT / "templates").rglob("*.html"):
            for handler in re.findall(r"""onclick\s*=\s*(["'])(.*?)\1""", template.read_text(), re.I | re.S):
                self.assertNotIn("navigator.clipboard", handler[1], template)
        for name in ("connector/page.html", "core/platform_runbook.html"):
            self.assertIn("partials/copy_button.html", (ROOT / "templates" / name).read_text())
        self.assertIn('class="btn sm copybtn"', (ROOT / "templates/partials/copy_button.html").read_text())
        self.assertIn('aria-live="polite"', (ROOT / "templates/partials/copy_button.html").read_text())

