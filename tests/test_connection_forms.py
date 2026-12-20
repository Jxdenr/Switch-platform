"""SMPP/HTTP connection forms use plain-English labels, fold technical fields away and keep sane defaults."""
from django.core.management import call_command
from django.test import TestCase

from crm.models import Account, Smsc
from crm.views import PANEL_TEXT, PANELS, panel_form
from tests.base import PortalMixin, make_login
from wholesale.models import VendorBind


class ConnectionFormTests(PortalMixin, TestCase):
    def setUp(self):
        call_command("seed_lookups", verbosity=0)
        self.client.force_login(make_login("owner", self.tenant))
        self.acc = Account.objects.create(title="Acme", is_supplier=True, is_client=True)

    def test_every_connection_field_is_explained(self):
        for kind in PANEL_TEXT:
            form = panel_form(kind)()
            for name, field in form.fields.items():
                self.assertTrue(field.help_text, f"{kind}.{name} has no help text")

    def test_smsc_form_is_plain_english_with_ton_folded_away(self):
        r = self.client.get(f"/accounts/{self.acc.pk}/smsc/new/")
        self.assertEqual(r.status_code, 200)
        for text in ("Sender number type (TON)", "Recipient number type (TON)", "Automatic (recommended)",
                     "More options", "Send and receive on one connection"):
            self.assertContains(r, text)
        for gone in ("Routing attrs", "Enforce dlr", "Src ton"):
            self.assertNotContains(r, gone)
        self.assertTrue(r.context["form"].initial.get("transceiver", True))
        self.assertNotContains(r, '<details class="fold advanced" open')

    def test_smsc_blank_ton_saves_as_automatic(self):
        r = self.client.post(f"/accounts/{self.acc.pk}/smsc/new/", {
            "title": "S", "ip": "10.0.0.1", "port": 2775, "username": "u", "password": "p",
            "transceiver": "on", "src_ton": "", "dst_ton": "1", "enabled": "on"})
        self.assertEqual(r.status_code, 302)
        s = Smsc.objects.get(title="S")
        self.assertIsNone(s.src_ton)
        self.assertEqual(s.dst_ton, 1)
        self.assertTrue(s.transceiver)
        r = self.client.get(f"/accounts/{self.acc.pk}/smsc/{s.pk}/")
        self.assertContains(r, '<details class="fold advanced" open')  # a value is set, so it shows

    def test_vendor_bind_npi_choice_saves(self):
        r = self.client.post(f"/accounts/{self.acc.pk}/vendor-bind/new/", {
            "title": "V", "host": "h", "port": 2775, "username": "u", "password": "p", "bind_mode": "trx",
            "tps": 10, "window": 10, "src_ton": "5", "src_npi": "", "enabled": "on"})
        self.assertEqual(r.status_code, 302)
        v = VendorBind.objects.get(title="V")
        self.assertEqual((v.src_ton, v.src_npi), (5, None))

    def test_unused_fields_removed_from_forms(self):
        self.assertNotIn("routing_attrs", PANELS["smsc"][1])
        self.assertNotIn("enforce_dlr", PANELS["smsc"][1])
        self.assertNotIn("dlr_wait_time", PANELS["smpp-user"][1])

    def test_wholesale_key_defaults_keep_more_options_closed(self):
        r = self.client.get(f"/accounts/{self.acc.pk}/wholesale-key/new/")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "More options")
        self.assertNotContains(r, '<details class="fold advanced" open')

    def test_new_account_titles_and_cancel(self):
        for kind in ("supplier", "client"):
            r = self.client.get(f"/accounts/new/?kind={kind}")
            self.assertContains(r, f"New {kind}")
            self.assertContains(r, f'href="/{kind}s/">Cancel', html=False)

    def test_unknown_account_kind_uses_internal_fallback(self):
        r = self.client.get("/accounts/new/", {"kind": "//example.test/escape"})
        self.assertContains(r, 'href="/accounts/">Cancel', html=False)
        self.assertContains(r, "New account")
        self.assertNotContains(r, "//example.test/escape")

    def test_smpp_login_rejects_long_and_duplicate_values(self):
        from crm.models import SmppUser
        url = f"/accounts/{self.acc.pk}/smpp-user/new/"
        data = {"title": "Test bind", "role": "supplier", "username": "testbind",
                "password": "1234567890", "enabled": "on"}
        r = self.client.post(url, data)
        self.assertContains(r, "SMPP allows a password of 8 characters at most")
        self.assertFalse(SmppUser.objects.filter(username="testbind").exists())
        data["password"] = "12345678"
        r = self.client.post(url, data, follow=True)
        self.assertContains(r, "Saved the SMPP login Test bind (testbind).")
        r = self.client.post(url, data)
        self.assertContains(r, "That login name is already used on the switch. Pick another.")
        self.assertNotContains(self.client.get(url), 'maxlength="8"', html=False)

    def test_sms_money_labels(self):
        for url in ("/sms/records/", "/sms/stats/"):
            r = self.client.get(url)
            self.assertContains(r, "Money in")
            self.assertContains(r, "Money out")
            for old in ('<b>Due in</b>', '<b>Due out</b>', '<th class="num">Due in</th>', '<th class="num">Due out</th>'):
                self.assertNotContains(r, old, html=False)
