"""Page structure (Dec 2026): header card with tabs, numbered form sections, route strip, row buttons."""
from django.core.management import call_command
from django.test import TestCase

from crm.models import Account, Smsc
from crm.views import PANEL_SECTIONS, PANELS, panel_form
from tests.base import PortalMixin, make_login


class PageStructureTests(PortalMixin, TestCase):
    def setUp(self):
        call_command("seed_lookups", verbosity=0)
        self.client.force_login(make_login("owner", self.tenant))
        self.sup = Account.objects.create(title="Acme Telecom", is_supplier=True)
        self.cli = Account.objects.create(title="Client Charlie", is_client=True)

    def test_every_section_names_real_fields_and_loses_none(self):
        for kind, secs in PANEL_SECTIONS.items():
            fields = PANELS[kind][1]
            named = [f for _, _, names in secs for f in names]
            self.assertFalse(set(named) - set(fields), f"{kind} names fields it doesn't have")
            form = panel_form(kind)()
            shown = [b.name for s in form.section_groups() for b in s["fields"] + s["more"]]
            self.assertCountEqual(shown, [b.name for b in form.visible_fields()], kind)

    def test_connection_form_has_header_strip_and_numbered_sections(self):
        r = self.client.get(f"/accounts/{self.sup.pk}/smsc/new/")
        self.assertContains(r, "<h1>New SMSC</h1>", html=False)
        self.assertContains(r, 'class="route out"')
        self.assertContains(r, "15.235.120.18 : 2775")
        self.assertContains(r, '<span class="fsec-step">4</span>', html=False)
        self.assertContains(r, "<h2>Their server</h2>", html=False)
        self.assertContains(r, 'data-f="port"')

    def test_sectioned_form_still_saves(self):
        r = self.client.post(f"/accounts/{self.sup.pk}/smsc/new/", {
            "title": "Acme SMSC", "ip": "203.0.113.10", "port": "2775", "username": "konek123",
            "password": "abc12345", "system_type": "", "transceiver": "on", "enabled": "on"})
        self.assertEqual(r.status_code, 302)
        self.assertTrue(Smsc.objects.filter(title="Acme SMSC", ip="203.0.113.10").exists())

    def test_short_form_stays_one_card(self):
        r = self.client.get(f"/accounts/{self.sup.pk}/prefix/new/")
        self.assertNotContains(r, "fsec-step")
        self.assertNotContains(r, 'class="route')

    def test_account_header_holds_badge_facts_and_tabs(self):
        r = self.client.get(f"/accounts/{self.cli.pk}/")
        self.assertContains(r, 'class="pagehead acchead tone-out"')
        self.assertContains(r, '<span class="ph-mono" aria-hidden="true">CC</span>', html=False)
        body = r.content.decode()
        head = body[body.index('class="pagehead acchead'):body.index("</nav></div>")]
        self.assertIn('class="tabs"', head)
        r = self.client.get(f"/wholesale/accounts/{self.cli.pk}/")
        self.assertContains(r, 'class="pagehead acchead tone-out"')
        self.assertContains(r, f'href="/wholesale/accounts/{self.cli.pk}/" class="on"')

    def test_initials(self):
        self.assertEqual(Account(title="Client Charlie").initials, "CC")
        self.assertEqual(Account(title="mmd").initials, "M")
        self.assertEqual(Account(title="Dream-SMS Ltd").initials, "DS")


class RowButtonsTests(PortalMixin, TestCase):
    """Connection rows show just Test and Edit; Capture moved onto the connection's own page (Jaden, 16 Dec)."""

    def setUp(self):
        self.client.force_login(make_login("owner", self.tenant))
        self.acc = Account.objects.create(title="Acme Telecom", is_supplier=True)
        self.smsc = Smsc.objects.create(account=self.acc, title="Acme SMSC", ip="203.0.113.10", port=2775,
                                        username="konek123", password="abc12345")

    def test_rows_have_no_capture_and_edit_page_does(self):
        self.assertNotContains(self.client.get(f"/accounts/{self.acc.pk}/"), "/captures/new/")
        r = self.client.get(f"/accounts/{self.acc.pk}/smsc/{self.smsc.pk}/")
        self.assertContains(r, f'href="/captures/new/smsc/{self.smsc.pk}/"')
        self.assertNotContains(self.client.get(f"/accounts/{self.acc.pk}/smsc/new/"), "/captures/new/")
