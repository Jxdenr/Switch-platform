"""Interconnect forms: both PDFs build, every box is explained, and a filled-in form becomes an import
workbook that the real batch import accepts with no problems."""
import pathlib
import sys
import tempfile

from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import TestCase

from crm.models import Account, Contact, SmppUser, Smsc
from imports.models import ImportBatch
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
    "company_name": "Big Carrier plc", "billing_name": "Pat Jones", "billing_email": "billing@big.example",
    "billing_phone": "+44 20 7946 0000", "noc_name": "NOC desk", "noc_email": "noc@big.example",
    "smsc_host": "198.51.100.8", "smsc_port": "2776", "smsc_system_id": "vend1", "smsc_password": "vpw12345",
    "smsc_tps": "50", "voice_ips": "203.0.113.10, 203.0.113.11",
}
CLIENT = {"company_name": "Acme Messaging", "billing_email": "accounts@acme.example", "recv_ips": "203.0.113.30",
          "client_system_id": "acme01", "client_password": "acmepw1",
          "term_ip1": "203.0.113.20", "term_port": "5080", "term_ip2": "sip.acme.example"}


class InterconnectFormTests(PortalMixin, TestCase):
    def setUp(self):
        call_command("seed_lookups", verbosity=0)
        self.client.force_login(make_login("owner", self.tenant))
        self.dir = pathlib.Path(tempfile.mkdtemp())
        make_forms.build_all(self.dir, "Test Co")

    def test_pdf_versions_build(self):
        # The Word forms are what we send (checked for one page by eye); the PDFs are kept for anyone who wants one.
        from pypdf import PdfReader
        for name in ("supplier", "client"):
            self.assertLessEqual(len(PdfReader(str(self.dir / f"{name}-interconnect-form.pdf")).pages), 2, name)

    def upload(self, workbook):
        r = self.client.post("/import/", {"file": SimpleUploadedFile("form.xlsx", workbook.read_bytes()),
                                          "existing": "skip", "connections": "off"})
        self.assertEqual(r.status_code, 302)
        batch = ImportBatch.objects.latest("pk")
        self.assertEqual(batch.report["problem_total"], 0, batch.report["problems"])
        self.client.post(f"/import/{batch.pk}/", {"action": "import"})
        return batch

    def test_filled_supplier_form_imports(self):
        o = to_import.convert(to_import.read_fields(fill(self.dir / "supplier-interconnect-form.pdf", SUPPLIER)),
                              vendor=True)
        self.assertEqual(o.problems, [])
        out = self.dir / "s.xlsx"
        o.save(out)
        self.upload(out)
        big = Account.objects.get(title="Big Carrier plc")
        self.assertTrue(big.is_supplier)
        self.assertEqual(big.billing_email, "billing@big.example")
        self.assertEqual(Contact.objects.get(account=big).first_name, "Pat")
        vb = VendorBind.objects.get(account=big)
        self.assertEqual((vb.host, vb.port, vb.tps), ("198.51.100.8", 2776, 50))
        self.assertTrue(Vendor.objects.filter(account=big).exists())
        self.assertTrue(any("noc@big.example" in v for _, _, v in o.by_hand))
        self.assertEqual([v for w, _, v in o.by_hand if "Origination" in w], ["203.0.113.10", "203.0.113.11"])

    def test_supplier_form_for_numbers_makes_an_smsc(self):
        o = to_import.convert(to_import.read_fields(fill(self.dir / "supplier-interconnect-form.pdf", SUPPLIER)))
        out = self.dir / "s2.xlsx"
        o.save(out)
        self.upload(out)
        self.assertEqual(Smsc.objects.get(account__title="Big Carrier plc").ip, "198.51.100.8")

    def test_filled_client_form_imports_and_makes_a_login(self):
        o = to_import.convert(to_import.read_fields(fill(self.dir / "client-interconnect-form.pdf", CLIENT)))
        self.assertEqual(o.problems, [])
        out = self.dir / "c.xlsx"
        o.save(out)
        self.upload(out)
        acme = Account.objects.get(title="Acme Messaging")
        self.assertTrue(acme.is_client)
        su = SmppUser.objects.get(account=acme)
        self.assertEqual((su.role, su.ip, su.username, su.password),
                         (SmppUser.CLIENT, "203.0.113.30", "acme01", "acmepw1"), "the login they chose")
        self.assertEqual([v for w, _, v in o.by_hand if "Termination" in w],
                         ["203.0.113.20:5080", "sip.acme.example:5080"])
        sent = [v for w, _, v in o.by_hand if w == "Send to them"]
        self.assertTrue(any(su.username in v and su.password in v for v in sent), "their login is ready to send")

    def test_word_forms_round_trip(self):
        import make_docx
        from docx import Document
        paths = make_docx.build_all(self.dir, "Konekta Tel Ltd", ("Jaden", "j@k.example", "+44"), ("Jaden", "j@k.example", "+44"))
        sup = Document(str(paths[0]))
        tables = sup.tables[2:]  # banner, our details, then one table per row of fields

        def type_in(table, col, text):
            table.rows[1].cells[2 * col].paragraphs[0].add_run(text)
        type_in(tables[0], 0, "Big Carrier plc")
        type_in(tables[1], 1, "billing@big.example")  # billing contact email
        type_in(tables[3], 0, "198.51.100.8")
        type_in(tables[3], 1, "2776")
        sup.save(str(paths[0]))
        f = make_docx.read_docx(paths[0])
        self.assertEqual((f["company_name"], f["smsc_host"], f["smsc_port"], f["smsc_system_id"], f["smsc_bind"]),
                         ("Big Carrier plc", "198.51.100.8", "2776", "Konek123", "Transceiver"))
        self.assertEqual(f["billing_email"], "billing@big.example")
        o = to_import.convert(f)
        self.assertEqual(o.problems, [])
        out = self.dir / "w.xlsx"
        o.save(out)
        self.upload(out)
        self.assertEqual(Smsc.objects.get(account__title="Big Carrier plc").port, 2776)
        cl = make_docx.read_docx(paths[1])
        self.assertIn("recv_ips", cl)

    def test_supplier_login_is_preset(self):
        f = to_import.read_fields(self.dir / "supplier-interconnect-form.pdf")
        self.assertEqual((f["smsc_system_id"], f["smsc_password"]), spec.OUR_LOGIN)
        self.assertLessEqual(len(spec.OUR_LOGIN[1]), 8)

    def test_client_with_no_choice_gets_a_made_up_login(self):
        o = to_import.convert(to_import.read_fields(fill(self.dir / "client-interconnect-form.pdf", {
            "company_name": "Shop Co", "billing_email": "a@shop.example", "recv_ips": "203.0.113.9"})))
        row = o.rows["SMPP logins to us"][0]
        self.assertEqual((row[1], len(row[2])), ("shopcorx", 8))

    def test_problems_are_flagged_not_guessed(self):
        o = to_import.convert(to_import.read_fields(fill(self.dir / "supplier-interconnect-form.pdf", {
            "smsc_host": "198.51.100.8", "smsc_system_id": "x", "smsc_password": "muchtoolong"})))
        self.assertIn("SMPP port is empty", " ".join(o.problems))
        text = " ".join(o.problems)
        self.assertIn("Company name is empty", text)
        self.assertIn("over 8 characters", text)
        self.assertIn("Billing contact email is empty", text)
