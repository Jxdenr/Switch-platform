"""Batch import: template, upload, check (saves nothing), import, re-run, problems, AI matching."""
import io
import json
import zipfile
from unittest.mock import patch
from decimal import Decimal
from types import SimpleNamespace

from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import TestCase

from core import tenancy
from core.models import Country, Currency, Profile
from crm.models import Account, Contact, HttpEndpoint, SmppUser, Smsc
from imports import ai
from imports.models import ImportBatch
from inventory.models import Allocation, BillingGroup, Number
from tests.base import PortalMixin, make_login, make_portal
from tests.explain_audit import missing
from wholesale.models import Customer, SellRate, Vendor, VendorBind


def xlsx(sheets):
    import openpyxl
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    for name, rows in sheets.items():
        ws = wb.create_sheet(name)
        for r in rows:
            ws.append(r)
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


# An export as another platform might give it: its own sheet and column names.
MESSY = {
    "Customers": [["Company", "Account Type", "CCY", "Terms", "E-mail", "Contact Person"],
                  ["Big Carrier", "Supplier", "GBP", "30/45", "noc@big.example", "Pat Jones"],
                  ["Acme", "Customer", "USD", "", "ops@acme.example", ""],
                  ["Shop Co", "client", "", "", "", ""]],
    "SMPP Users": [["Customer", "System ID", "Password", "IP Whitelist", "Type"],
                   ["Big Carrier", "bigc01", "pw123456", "203.0.113.10", "supplier"],
                   ["Acme", "acme01", "acmepw", "", "client"],
                   ["Shop Co", "shop01", "shoppw", "", "outbound"]],
    "SMSC": [["Supplier", "SMSC IP", "Port", "System ID", "Password", "Purpose"],
             ["Big Carrier", "198.51.100.7", "2776", "ourlogin", "ourpw", "numbers"],
             ["Big Carrier", "198.51.100.8", "", "vend1", "vpw", "vendor"]],
    "HTTP": [["Client", "Callback URL"], ["Acme", "https://acme.example/sms"]],
    "Ranges": [["Vendor", "Range Name", "Country", "Rate", "Payout"],
               ["Big Carrier", "UK Mobile 1", "GB", "0.005", "0.003"]],
    "DIDs": [["MSISDN", "Range", "Allocated To", "Rate Out"],
             ["+44 7700 900501", "UK Mobile 1", "Acme", "0.004"],
             ["447700900502", "UK Mobile 1", "Acme", ""],
             ["07700 900503", "UK Mobile 1", "", ""]],
    "Rate card": [["Customer", "Price Type", "Destination", "Price"], ["Shop Co", "sell", "United Kingdom", "0.025"]],
}


class ImportTests(PortalMixin, TestCase):
    def setUp(self):
        call_command("seed_lookups", verbosity=0)
        self.owner = make_login("owner", self.tenant)
        self.client.force_login(self.owner)

    def upload(self, data, name="export.xlsx", **opts):
        f = SimpleUploadedFile(name, data)
        r = self.client.post("/import/", {"file": f, "existing": "skip", "connections": "off", **opts})
        self.assertEqual(r.status_code, 302, getattr(r, "context", None) and r.context["form"].errors)
        return ImportBatch.objects.latest("pk")

    def test_compressed_workbook_rejected_before_parsing_or_saving(self):
        data = io.BytesIO()
        with zipfile.ZipFile(data, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("xl/worksheets/sheet1.xml", b" " * (256 * 1024))
        with patch("imports.reader._xlsx") as parse:
            response = self.client.post("/import/", {
                "file": SimpleUploadedFile("small.xlsx", data.getvalue()),
                "existing": "skip", "connections": "off",
            })
        self.assertContains(response, "too heavily compressed")
        parse.assert_not_called()
        self.assertFalse(ImportBatch.objects.exists())

    def test_unpacked_budget_is_shared_across_members(self):
        from imports import reader
        data = io.BytesIO()
        with zipfile.ZipFile(data, "w") as archive:
            archive.writestr("content.xml", b"12345")
            archive.writestr("other.xml", b"67890")
        with patch.object(reader, "MAX_UNPACKED", 9):
            for ext in ("xlsx", "docx", "ods", "numbers"):
                with self.subTest(ext=ext), self.assertRaisesRegex(reader.FileProblem, "expands"):
                    reader.read(SimpleUploadedFile("table." + ext, data.getvalue()))

    def test_oversized_number_csv_rejected_before_adding_numbers(self):
        supplier = Account.objects.create(title="Synthetic Supplier", is_supplier=True)
        group = BillingGroup.objects.create(title="Synthetic", supplier=supplier, routing_type="sms",
                                            country=Country.objects.get(name="United Kingdom"),
                                            currency=Currency.objects.get(code="GBP"))
        data = b"442079460100\n".ljust(16 * 1024 * 1024)
        response = self.client.post("/numbers/add/", {
            "billing_group": group.pk, "mode": "csv", "file": SimpleUploadedFile("numbers.csv", data),
        })
        self.assertContains(response, "bigger than 15 MB")
        self.assertFalse(Number.objects.filter(billing_group=group).exists())

    def test_messy_export_checks_without_saving_then_imports(self):
        batch = self.upload(xlsx(MESSY))
        self.assertEqual(batch.report["problem_total"], 0, batch.report["problems"])
        self.assertFalse(Account.objects.exists(), "a check must save nothing")
        counts = {k["key"]: k["new"] for k in batch.report["kinds"]}
        self.assertEqual(counts, {"accounts": 3, "smpp_logins": 3, "connections": 2, "endpoints": 1,
                                  "billing_groups": 1, "numbers": 3, "rates": 1})
        page = self.client.get(f"/import/{batch.pk}/")
        self.assertContains(page, "Import 14 rows")

        self.client.post(f"/import/{batch.pk}/", {"action": "import"})
        batch.refresh_from_db()
        self.assertEqual(batch.status, ImportBatch.IMPORTED)
        self.assertEqual(batch.sheets[0]["rows"], [], "passwords must not be kept after import")
        big = Account.objects.get(title="Big Carrier")
        self.assertTrue(big.is_supplier and not big.is_client)
        self.assertEqual(big.payment_terms.title, "30/45")
        self.assertEqual(Contact.objects.get(account=big).first_name, "Pat")
        self.assertEqual(Account.objects.get(title="Acme").currency.code, "USD")
        su = SmppUser.objects.get(username="acme01")
        self.assertEqual(su.role, SmppUser.CLIENT)
        self.assertFalse(su.enabled, "connections start switched off")
        self.assertEqual(SmppUser.objects.get(username="shop01").role, SmppUser.WHOLESALE)
        self.assertEqual(Smsc.objects.get(account=big).port, 2776)
        self.assertEqual(VendorBind.objects.get(account=big).host, "198.51.100.8")
        self.assertTrue(Vendor.objects.filter(account=big).exists())
        self.assertTrue(Customer.objects.filter(account__title="Shop Co").exists())
        self.assertTrue(HttpEndpoint.objects.filter(account__title="Acme").exists())
        g = BillingGroup.objects.get(title="UK Mobile 1")
        self.assertEqual(g.rates.get().rate_in, Decimal("0.005"))
        self.assertEqual(sorted(Number.objects.values_list("number", flat=True)),
                         ["447700900501", "447700900502", "447700900503"])
        a1 = Allocation.objects.get(number__number="447700900501")
        self.assertEqual(a1.rates.get().rate_out, Decimal("0.004"))
        a2 = Allocation.objects.get(number__number="447700900502")
        self.assertEqual(a2.rates.get().rate_out, Decimal("0.003"), "blank client rate = the group's rate out")
        self.assertFalse(Allocation.objects.filter(number__number="447700900503").exists())
        self.assertEqual(SellRate.objects.get().rate, Decimal("0.025"))
        result = self.client.get(f"/import/{batch.pk}/")
        self.assertContains(result, "Switching connections over")

        # Running the same file again changes nothing and makes no duplicates.
        again = self.upload(xlsx(MESSY))
        self.assertEqual(again.report["good"], 0)
        self.assertEqual(again.report["kept"], 14)
        self.client.post(f"/import/{again.pk}/", {"action": "import"})
        self.assertEqual(Account.objects.count(), 3)
        self.assertEqual(Number.objects.count(), 3)

    def test_update_mode_changes_existing(self):
        Account.objects.create(title="Acme", is_client=True)
        batch = self.upload(xlsx({"Accounts": [["Company name", "Type", "Billing email"],
                                               ["Acme", "Both", "new@acme.example"]]}), existing="update")
        self.client.post(f"/import/{batch.pk}/", {"action": "import", "existing": "update"})
        acc = Account.objects.get(title="Acme")
        self.assertTrue(acc.is_supplier and acc.is_client)
        self.assertEqual(acc.billing_email, "new@acme.example")

    def test_problems_are_explained_per_row(self):
        other = make_portal("Other portal")
        with tenancy.use_tenant(other):
            o = Account.objects.create(title="Theirs", is_supplier=True)
            SmppUser.objects.create(account=o, title="t", username="taken01", password="x")
            g = BillingGroup.objects.create(supplier=o, title="G", country=Country.objects.get(iso2="GB"),
                                           currency=Currency.objects.get(code="GBP"))
            Number.objects.create(number="447700900999", billing_group=g)
        data = xlsx({
            "Suppliers and clients": [["Company name", "Type"], ["Sup", "Supplier"], ["Bad", "Martian"]],
            "SMPP logins to us": [["Company", "Login name", "Password"], ["Nobody", "x1", "pw"],
                                  ["Sup", "taken01", "pw"], ["Sup", "ok01", "waytoolongpassword"]],
            "Billing groups": [["Supplier", "Billing group name", "Country", "Rate in"],
                               ["Sup", "UK", "Narnia", "0.01"], ["Sup", "UK2", "GB", "abc"],
                               ["Sup", "UK3", "GB", "0.01"]],
            "Numbers": [["Number", "Billing group"], ["4.47701E+11", "UK3"], ["447700900999", "UK3"],
                        ["447700900500", "Missing group"]],
        })
        batch = self.upload(data)
        msgs = " | ".join(p["msg"] for p in batch.report["problems"])
        for expected in ("Martian", "No supplier or client called “Nobody”", "already used by another company",
                         "Password", "Narnia", "“abc” isn't a number", "scientific notation",
                         "already on this switch under another company", "No billing group called “Missing group”"):
            self.assertIn(expected, msgs)
        self.assertEqual(batch.report["problem_total"], 9, msgs)
        self.client.post(f"/import/{batch.pk}/", {"action": "import"})
        self.assertEqual(Account.objects.count(), 1)
        self.assertEqual(BillingGroup.objects.count(), 1)
        self.assertFalse(Number.objects.exists())

    def test_csv_with_semicolons_and_column_remap(self):
        csv = "Firma;Art;Waehrung\nAcme;Client;EUR\n".encode()
        batch = self.upload(csv, name="accounts.csv")
        self.assertEqual(batch.sheets[0]["kind"], "accounts", "the file name says what it holds")
        self.assertEqual(batch.report["good"], 0)  # name and type not matched yet
        page = self.client.get(f"/import/{batch.pk}/")
        self.assertContains(page, "Still needed")
        self.client.post(f"/import/{batch.pk}/", {"action": "check", "s0-kind": "accounts", "s0c0-column": "name",
                                                  "s0c1-column": "type", "s0c2-column": "currency"})
        batch.refresh_from_db()
        self.assertEqual(batch.report["good"], 1)
        self.client.post(f"/import/{batch.pk}/", {"action": "import", "s0-kind": "accounts",
                                                  "s0c0-column": "name", "s0c1-column": "type",
                                                  "s0c2-column": "currency"})
        self.assertEqual(Account.objects.get().currency.code, "EUR")

    def test_ai_matches_columns_it_is_told_about(self):
        sheets = [{"name": "Sheet1", "headers": ["Firma", "Rolle", "Passwort"],
                   "rows": [["Acme", "client", "secret"]], "kind": "", "mapping": ["", "", ""]}]
        seen = {}

        class FakeApi:
            class messages:
                @staticmethod
                def create(**kw):
                    seen.update(kw)
                    answer = {"sheets": [{"sheet": 0, "kind": "accounts", "columns": [
                        {"index": 0, "field": "name"}, {"index": 1, "field": "type"},
                        {"index": 2, "field": "made_up"}]}]}
                    return SimpleNamespace(stop_reason="end_turn",
                                           content=[SimpleNamespace(type="text", text=json.dumps(answer))])
        self.assertEqual(ai.suggest(sheets, api=FakeApi), 1)
        self.assertEqual(sheets[0]["mapping"], ["name", "type", ""])
        self.assertTrue(sheets[0]["ai"])
        prompt = seen["messages"][0]["content"]
        self.assertNotIn("secret", prompt, "passwords never go to the AI")

    def test_template_round_trip_and_downloads(self):
        r = self.client.get("/import/template.xlsx")
        self.assertEqual(r.status_code, 200)
        import openpyxl
        wb = openpyxl.load_workbook(io.BytesIO(r.content))
        self.assertEqual(wb.sheetnames[0], "Start here")
        self.assertEqual(len(wb.sheetnames), 8)
        ws = wb["Numbers"]
        ws.append(["447700900123", "Nope"])
        out = io.BytesIO()
        wb.save(out)
        batch = self.upload(out.getvalue(), name="template.xlsx")
        kinds = {s["name"]: s["kind"] for s in batch.sheets}
        self.assertEqual(kinds["Numbers"], "numbers")
        self.assertEqual(kinds["SMPP logins to us"], "smpp_logins")
        self.assertNotIn("Start here", kinds)
        self.assertEqual(self.client.get("/import/template/numbers.csv").status_code, 200)
        self.assertEqual(self.client.get("/import/guide/").status_code, 200)

    def test_owner_only_and_portal_isolation(self):
        batch = self.upload(xlsx({"Accounts": [["Company name", "Type"], ["A", "Client"]]}))
        member = make_login("member", self.tenant, role=Profile.ROLE_MEMBER)
        self.client.force_login(member)
        self.assertEqual(self.client.get("/import/").status_code, 403)
        other = make_portal("Other")
        self.client.force_login(make_login("otherowner", other))
        with tenancy.use_tenant(other):
            self.assertEqual(self.client.get(f"/import/{batch.pk}/").status_code, 404)

    def test_every_thing_on_the_pages_is_explained(self):
        from imports.views import UploadForm
        self.assertEqual([n for n, f in UploadForm().fields.items() if not f.help_text], [])
        batch = self.upload(xlsx(MESSY))
        problems = {}
        for url in ("/import/", "/import/guide/", f"/import/{batch.pk}/"):
            r = self.client.get(url)
            found = missing(r.content.decode(), r.resolver_match.url_name)
            if found:
                problems[url] = found
        self.client.post(f"/import/{batch.pk}/", {"action": "import"})
        r = self.client.get(f"/import/{batch.pk}/")
        found = missing(r.content.decode(), r.resolver_match.url_name)
        if found:
            problems["after import"] = found
        self.assertEqual(problems, {})


class ImportSummaryReadsAsOneImport(PortalMixin, TestCase):
    """Jaden, 2026-12-16: 10 billing groups x 10 numbers showed "Billing groups 10" and "Numbers 10" as if unrelated.
    The numbers must be counted in full and shown inside the groups they went into."""

    def setUp(self):
        call_command("seed_lookups", verbosity=0)
        self.owner = make_login("owner", self.tenant)
        Account.objects.create(title="Core", is_supplier=True)

    def test_ten_groups_of_ten_numbers(self):
        from assistant.tools import Ctx
        from connector import tools as ct
        groups = [{"supplier": "Core", "title": f"UK Range {i}", "country": "GB", "rate_in": "0.01"} for i in range(10)]
        ranges = [{"from": f"4477009{i:02d}000", "to": f"4477009{i:02d}009", "billing_group": f"UK Range {i}"}
                  for i in range(10)]
        res = ct.prepare_import(Ctx(self.owner), rows={"billing_groups": groups}, number_ranges=ranges)
        self.assertEqual(res["check"]["summary"], "10 new billing groups, with 100 new numbers in them (10 in each).")
        done = ct.confirm_import(Ctx(self.owner), res["import_id"])
        self.assertEqual(done["result"]["would_add_or_update"]["Numbers, inside those billing groups"]["new"], 100)
        self.assertEqual(Number.objects.count(), 100)
        self.assertEqual(set(done["result"]["numbers_per_billing_group"].values()), {10})
        self.client.force_login(self.owner)
        page = self.client.get(f"/import/{res['import_id']}/")
        self.assertContains(page, "10 new billing groups, with 100 new numbers in them (10 in each).")
        self.assertContains(page, "Numbers in each billing group")
        self.assertContains(page, "↳ Numbers, inside those billing groups")
        self.assertEqual(page.content.decode().count("<td>UK Range "), 10)
        self.assertEqual(missing(page.content.decode(), "import_check"), [])
