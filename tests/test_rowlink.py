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
