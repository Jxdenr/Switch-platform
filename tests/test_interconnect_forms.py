"""Interconnect forms: both PDFs build, every box is explained, and a filled-in form becomes an import
workbook that the real batch import accepts with no problems."""
import io
import pathlib
import sys
import tempfile

from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import TestCase

from crm.models import Account, Contact, HttpEndpoint, SmppUser, Smsc
from imports.models import ImportBatch
from inventory.models import BillingGroup
from tests.base import PortalMixin, make_login
from wholesale.models import Vendor, VendorBind

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "scripts/interconnect"))
import make_forms  # noqa: E402
import spec  # noqa: E402
import to_import  # noqa: E402


def fill(pdf_path, values):
    from pypdf import PdfReader, PdfWriter
    from pypdf.generic import NameObject
    w = PdfWriter(clone_from=PdfReader(str(pdf_path)))
    texts = {k: v for k, v in values.items() if v is not True}
    for page in w.pages:
        w.update_page_form_field_values(page, texts, auto_regenerate=False)
        for a in page.get("/Annots", []):
            a = a.get_object()
            if values.get(a.get("/T")) is True:
                a[NameObject("/V")] = NameObject("/Yes")
                a[NameObject("/AS")] = NameObject("/Yes")
    out = pdf_path.with_name("filled-" + pdf_path.name)
    with open(out, "wb") as f:
        w.write(f)
    return out


SUPPLIER = {
    "company_name": "Big Carrier plc", "billing_email": "billing@big.example", "main_name": "Pat Jones",
    "main_email": "pat@big.example", "main_phone": "+44 20 7946 0000", "address1": "1 High Street",
    "address2": "London", "postcode": "EC1A 1AA", "noc_name": "NOC desk", "noc_email": "noc@big.example",
    "currency": "USD - USA Dollar", "bank_iban": "GB29NWBK60161331926819",
    "svc_numbers": True, "svc_voice": True, "svc_termination": True,
    "in_method": "We connect to your server (SMPP)", "smsc_host": "198.51.100.7", "smsc_port": "2776",
    "smsc_system_id": "ourlogin", "smsc_password": "pw123456",
    "range1_country": "United Kingdom", "range1_network": "Vodafone", "range1_sms_price": "0.005",
    "range1_call_price": "0.01", "range2_country": "Angola", "range2_sms_price": "0.02",
    "voice_ip1": "203.0.113.10",
    "vendor_host": "198.51.100.8", "vendor_system_id": "vend1", "vendor_password": "vpw12345",
    "vendor_tps": "50", "vendor_src_ton": "Sender name, e.g. MYBRAND (5)",
}
CLIENT = {
    "company_name": "Acme Messaging", "billing_email": "accounts@acme.example",
    "svc_receive": True, "svc_send": True, "svc_calls": True,
    "out_method": "We send each SMS to your web address (HTTP)", "http_url": "https://acme.example/sms",
    "term_ip1": "203.0.113.20:5080", "send_ips": "203.0.113.30", "send_senders": "ACME",
}


class InterconnectFormTests(PortalMixin, TestCase):
    def setUp(self):
        call_command("seed_lookups", verbosity=0)
        self.client.force_login(make_login("owner", self.tenant))
        self.dir = pathlib.Path(tempfile.mkdtemp())
        make_forms.build_all(self.dir, "Test Co")

    def test_every_box_is_explained(self):
        for key, (_, items) in spec.FORMS.items():
            for it in items:
                fields = it.fields if isinstance(it, spec.Row) else it.cols if isinstance(it, spec.Table) else []
                for f in fields:
                    if f.kind != "check" and f.key not in {"address2", "postcode"}:
                        self.assertTrue(f.help, f"{key}: {f.label} has no explanation")
                    if f.kind == "choice":
                        self.assertIn(f.default or f.options[0], f.options, f.label)

    def test_lists_are_the_full_standard(self):
        self.assertGreater(len(spec.COUNTRIES), 230)
        self.assertGreater(len(spec.CURRENCIES), 150)
        self.assertIn("Europe/London", spec.TIME_ZONES)

    def upload(self, workbook):
        r = self.client.post("/import/", {"file": SimpleUploadedFile("form.xlsx", workbook.read_bytes()),
                                          "existing": "skip", "connections": "off"})
        self.assertEqual(r.status_code, 302)
        batch = ImportBatch.objects.latest("pk")
        self.assertEqual(batch.report["problem_total"], 0, batch.report["problems"])
        self.client.post(f"/import/{batch.pk}/", {"action": "import"})
        return batch

    def test_filled_supplier_form_imports(self):
        o = to_import.convert(to_import.read_fields(fill(self.dir / "supplier-interconnect-form.pdf", SUPPLIER)))
        self.assertEqual(o.problems, [])
        out = self.dir / "s.xlsx"
        o.save(out)
        self.upload(out)
        big = Account.objects.get(title="Big Carrier plc")
        self.assertTrue(big.is_supplier)
        self.assertEqual(big.currency.code, "USD")
        self.assertEqual(big.payment_terms.title, "30/45")
        self.assertEqual(Contact.objects.get(account=big).email, "pat@big.example")
        self.assertEqual(Smsc.objects.get(account=big).port, 2776)
        vb = VendorBind.objects.get(account=big)
        self.assertEqual((vb.host, vb.tps), ("198.51.100.8", 50))
        self.assertTrue(Vendor.objects.filter(account=big).exists())
        uk = BillingGroup.objects.get(country__name="United Kingdom")
        self.assertEqual(uk.routing_type, BillingGroup.BOTH)
        self.assertEqual(BillingGroup.objects.get(country__name="Angola").routing_type, BillingGroup.SMS)
        hand = {(w, what): v for w, what, v in o.by_hand}
        self.assertIn("203.0.113.10", [v for (w, _), v in hand.items() if "Origination" in w])
        self.assertTrue(any("IBAN: GB29" in v for v in hand.values()))
        self.assertTrue(any("(5)" in v for v in hand.values()), "sender TON goes on the by-hand list")

    def test_filled_client_form_imports_and_makes_logins(self):
        o = to_import.convert(to_import.read_fields(fill(self.dir / "client-interconnect-form.pdf", CLIENT)))
        self.assertEqual(o.problems, [])
        out = self.dir / "c.xlsx"
        o.save(out)
        self.upload(out)
        acme = Account.objects.get(title="Acme Messaging")
        self.assertTrue(acme.is_client)
        self.assertEqual(HttpEndpoint.objects.get(account=acme).url, "https://acme.example/sms")
        su = SmppUser.objects.get(account=acme)
        self.assertEqual((su.role, su.ip, len(su.password)), (SmppUser.WHOLESALE, "203.0.113.30", 8))
        sent = [v for w, _, v in o.by_hand if w == "Send to them"]
        self.assertTrue(any(su.username in v and su.password in v for v in sent), "their login is ready to send")
        self.assertIn("203.0.113.20:5080", [v for w, _, v in o.by_hand if "Termination" in w])

    def test_problems_are_flagged_not_guessed(self):
        o = to_import.convert(to_import.read_fields(fill(self.dir / "supplier-interconnect-form.pdf", {
            "svc_termination": True, "vendor_host": "198.51.100.8", "vendor_system_id": "x",
            "vendor_password": "muchtoolong"})))
        text = " ".join(o.problems)
        self.assertIn("Company name is empty", text)
        self.assertIn("over 8 characters", text)
        self.assertIn("Billing email is empty", text)
