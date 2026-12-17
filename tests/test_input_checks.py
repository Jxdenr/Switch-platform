"""Bad connection settings are refused before they reach the switch; odd page addresses don't crash."""
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.test import SimpleTestCase, TestCase

from core.params import as_id, as_int
from core.validators import validate_host
from crm.models import Account, Smsc
from tests.base import PortalMixin, make_login


class HostTests(SimpleTestCase):
    def test_good(self):
        for v in ("203.0.113.10", "2001:db8::1", "smpp.example.com", "localhost", "jasmin", "a-b.example.co.uk."):
            validate_host(v)

    def test_bad(self):
        for v in ("999.1.1.1", "203.0.113.10:2775", "http://smpp.example.com", "smpp example.com", "1.2.3",
                  "host/path", "", "-bad.example.com"):
            with self.assertRaises(ValidationError, msg=v):
                validate_host(v)

    def test_params(self):
        self.assertEqual(as_id("12"), 12)
        for v in ("abc", "-1", "0", "", None, "99999999999999999999", "1.5"):
            self.assertIsNone(as_id(v), v)
        self.assertEqual(as_int("abc", 50, 10, 1000), 50)
        self.assertEqual(as_int("5", 50, 10, 1000), 10)
        self.assertEqual(as_int("99999", 50, 10, 1000), 1000)


class FormTests(PortalMixin, TestCase):
    def setUp(self):
        call_command("seed_lookups", verbosity=0)
        self.client.force_login(make_login("owner", self.tenant))
        self.sup = Account.objects.create(title="Acme Telecom", is_supplier=True, is_client=True)

    def smsc(self, **over):
        data = {"title": "Acme SMSC", "ip": "203.0.113.10", "port": "2775", "username": "konek123",
                "password": "abc12345", "system_type": "", "transceiver": "on", "enabled": "on", **over}
        return self.client.post(f"/accounts/{self.sup.pk}/smsc/new/", data)

    def test_smsc_refuses_bad_address_and_port(self):
        for over in ({"ip": "203.0.113.10:2775"}, {"ip": "999.1.1.1"}, {"port": "0"}, {"port": "70000"}):
            r = self.smsc(**over)
            self.assertEqual(r.status_code, 200, over)
        self.assertFalse(Smsc.objects.exists())
        self.assertEqual(self.smsc(ip="smsc.example.com").status_code, 302)

    def test_client_bind_refuses_zero_speed(self):
        from wholesale.models import VendorBind
        base = {"title": "Out", "host": "203.0.113.20", "port": "2775", "username": "konek1", "password": "pw123456",
                "system_type": "", "bind_mode": "trx", "tps": "10", "window": "10", "src_ton": "", "src_npi": "",
                "enabled": "on"}
        for over in ({"tps": "0"}, {"window": "0"}, {"host": "http://x.example.com"}):
            r = self.client.post(f"/accounts/{self.sup.pk}/vendor-bind/new/", {**base, **over})
            self.assertEqual(r.status_code, 200, over)
        self.assertFalse(VendorBind.objects.exists())

    def test_account_refuses_bad_vat_and_billing_email(self):
        from core.validators import validate_email_list
        validate_email_list("a@acme.com, b@acme.com; c@acme.com")
        r = self.client.get(f"/accounts/{self.sup.pk}/edit/")
        self.assertEqual(r.status_code, 200)
        base = {"title": "Acme Telecom", "is_supplier": "on", "is_client": "on"}
        for over in ({"vat_rate": "-5"}, {"vat_rate": "500"}, {"billing_email": "nope"},
                     {"billing_email": "a@acme.com, finance at acme"}):
            r = self.client.post("/accounts/new/?kind=supplier", {**base, "title": "Bad Co", **over})
            self.assertEqual(r.status_code, 200, over)
        self.assertFalse(Account.objects.filter(title="Bad Co").exists())
        r = self.client.post("/accounts/new/?kind=supplier", {**base, "title": "Good Co", "vat_rate": "20",
                                                               "billing_email": "a@acme.com; b@acme.com"})
        self.assertEqual(r.status_code, 302)

    def test_odd_filters_show_nothing_instead_of_crashing(self):
        for url in ("/sms/records/?supplier=abc", "/sms/records/?per=abc", "/numbers/?group=-1",
                    "/billing-groups/new/?supplier=abc", "/numbers/allocate/?group=abc&country=x",
                    "/voice/cdrs/?client=99999999999999999999", "/wholesale/messages/?customer=abc",
                    "/billing-groups/?country=abc", "/sms/ticker/?format=json&after=abc"):
            self.assertEqual(self.client.get(url).status_code, 200, url)

    def test_csv_downloads_stream_inside_the_portal(self):
        r = self.client.get("/sms/records/?export=csv")
        self.assertTrue(r.streaming)
        self.assertIn(b"Date", r.getvalue())
