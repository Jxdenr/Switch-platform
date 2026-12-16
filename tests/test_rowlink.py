"""Whole rows open the company's page (Jaden, Dec 2026): Bind status, Suppliers/Clients lists and the dashboard's
"binds down" lines. The name stays a real link and Capture keeps working as its own link."""
from pathlib import Path

from django.conf import settings
from django.core.management import call_command
from django.test import TestCase

from crm.models import Account, SmppUser
from tests.base import PortalMixin, make_login

ROOT = Path(settings.BASE_DIR)


class RowLinks(PortalMixin, TestCase):
    def setUp(self):
        call_command("seed_lookups", verbosity=0)
        self.client.force_login(make_login("owner", self.tenant))
        self.sup = Account.objects.create(title="Down Co", is_supplier=True)
        self.bind = SmppUser.objects.create(account=self.sup, title="main", username="downco", password="pw",
                                            enabled=True, bound=False)

    def test_bind_status_row_opens_account_and_keeps_capture(self):
        html = self.client.get("/binds/").content.decode()
        href = f"/accounts/{self.sup.pk}/"
        self.assertIn(f'<tr class="rowlink" data-href="{href}"', html)
        self.assertIn(f'<a class="rowlink-main" href="{href}">Down Co</a>', html)
        self.assertIn("Open account →", html)
        self.assertIn(f"/captures/new/smpp-user/{self.bind.pk}/", html)

    def test_supplier_list_rows_open_account(self):
        html = self.client.get("/suppliers/").content.decode()
        self.assertIn(f'<tr class="rowlink" data-href="/accounts/{self.sup.pk}/"', html)

    def test_dashboard_down_lines_link_to_account(self):
        html = self.client.get("/").content.decode()
        self.assertIn(f'class="attn-title" href="/accounts/{self.sup.pk}/"', html)

    def test_script_loaded(self):
        self.assertIn("js/rowlink.js", self.client.get("/binds/").content.decode())


class RowLinkScript(TestCase):
    def test_nested_controls_and_selection_are_left_alone(self):
        js = (ROOT / "static/js/rowlink.js").read_text()
        for bit in ("closest(skip)", "a,button,input", "isCollapsed", "auxclick", "metaKey"):
            self.assertIn(bit, js)

    def test_connection_card_headers_stay_one_line(self):
        css = (ROOT / "static/css/app.css").read_text()
        self.assertIn(".dhead{flex-wrap:nowrap}", css)


class CompactConnections(PortalMixin, TestCase):
    """Account page connection cards show name + status + actions only; the row opens a read-only details page."""

    def setUp(self):
        call_command("seed_lookups", verbosity=0)
        self.client.force_login(make_login("owner", self.tenant))
        self.acc = Account.objects.create(title="Charlie", is_client=True)
        self.bind = SmppUser.objects.create(account=self.acc, title="Charlie SMPP receiver", username="charlie",
                                            password="secret1", role=SmppUser.CLIENT, ip="203.0.113.9")

    def test_card_is_compact_and_row_opens_details(self):
        html = self.client.get(f"/accounts/{self.acc.pk}/").content.decode()
        view = f"/accounts/{self.acc.pk}/smpp-user/{self.bind.pk}/view/"
        self.assertIn('<table class="conn-list">', html)
        self.assertIn(f'data-href="{view}"', html)
        self.assertNotIn(">charlie</td>", html)  # username lives on the details page now
        for action in (f"/tests/new/smpp-user/{self.bind.pk}/", f"/accounts/{self.acc.pk}/smpp-user/{self.bind.pk}/"):
            self.assertIn(action, html)
        self.assertNotIn(f"/captures/new/smpp-user/{self.bind.pk}/", html)  # Test + Edit only; Capture is on the details page

    def test_details_page_shows_everything_but_the_password(self):
        r = self.client.get(f"/accounts/{self.acc.pk}/smpp-user/{self.bind.pk}/view/")
        self.assertEqual(r.status_code, 200)
        html = r.content.decode()
        self.assertIn("charlie", html)
        self.assertIn("203.0.113.9", html)
        self.assertNotIn("secret1", html)
        self.assertIn("Set (hidden)", html)
        self.assertIn(f"/captures/new/smpp-user/{self.bind.pk}/", html)

    def test_details_page_is_portal_scoped(self):
        other = Account.objects.create(title="Other", is_client=True)
        r = self.client.get(f"/accounts/{other.pk}/smpp-user/{self.bind.pk}/view/")
        self.assertEqual(r.status_code, 404)
