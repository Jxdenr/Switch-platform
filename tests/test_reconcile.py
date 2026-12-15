"""Check a bill: a company's bill or CDRs (or an old platform's records) compared with our own records."""
import io
from datetime import date, datetime, timedelta, timezone as dt_tz
from decimal import Decimal
from zoneinfo import ZoneInfo

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase

from core.models import Profile
from crm.models import Account
from reconcile import engine, fields
from reconcile.models import Reconciliation as R
from tests.base import PortalMixin, make_login
from tests.explain_audit import missing
from tests.test_wholesale import world
from wholesale.models import OutboundMessage as M

UTC = dt_tz.utc
DAY1 = datetime(2026, 11, 3, 10, 0, tzinfo=UTC)


def csv_file(rows, name="bill.csv"):
    buf = io.StringIO()
    for r in rows:
        buf.write(",".join(str(c) for c in r) + "\n")
    return SimpleUploadedFile(name, buf.getvalue().encode(), content_type="text/csv")


def sent(customer, vendor, country, n, buy, at=DAY1, dest="447700900{:03d}", status=M.DELIVERED):
    M.objects.bulk_create([M(created_at=at + timedelta(minutes=i), customer=customer, vendor=vendor, country=country,
                             source="X", destination=dest.format(i), payload=b"", status=status,
                             sell_rate=Decimal("0.030"), buy_rate=Decimal(buy), charged=Decimal(0 if status == M.REFUSED else "0.030"))
                           for i in range(n)])


class ParsingTests(TestCase):
    def test_numbers_money_and_durations(self):
        self.assertEqual(engine.to_decimal("1,234.50"), Decimal("1234.50"))
        self.assertEqual(engine.to_decimal("1.234,50"), Decimal("1234.50"))
        self.assertEqual(engine.to_decimal("GBP 0.005"), Decimal("0.005"))
        self.assertEqual(engine.to_decimal("0,005"), Decimal("0.005"))
        self.assertEqual(engine.to_decimal("(12.00)"), Decimal("-12.00"))
        self.assertIsNone(engine.to_decimal("n/a"))
        self.assertEqual(engine.to_seconds("0:01:23"), Decimal("83"))
        self.assertEqual(engine.to_minutes("1:30"), Decimal("1.5"))

    def test_dates_in_the_ways_platforms_write_them(self):
        z = ZoneInfo("UTC")
        want = datetime(2026, 4, 3, 10, 5, 0, tzinfo=z)
        for v in ("2026-04-03 10:05:00", "2026-04-03T10:05:00Z", "03/04/2026 10:05", "20260403100500",
                  "03.04.2026 10:05:00", "03/04/26 10:05 AM", "1775210700"):
            self.assertEqual(engine.to_datetime(v, z), want, v)
        self.assertEqual(engine.to_datetime("04/03/2026 10:05", z, "mdy"), want)
        self.assertEqual(engine.date_order(["01/02/2026", "13/02/2026"]), "dmy")
        self.assertEqual(engine.date_order(["01/02/2026", "02/13/2026"]), "mdy")
        # A time in the file's own zone is read in that zone.
        self.assertEqual(engine.to_datetime("2026-04-03 11:05", ZoneInfo("Europe/London")), want)

    def test_column_names_other_platforms_use(self):
        self.assertEqual(fields.auto_map(["Submit Date", "MSISDN", "Country", "Qty", "Unit Price", "Total (GBP)"]),
                         ["date", "number", "destination", "count", "rate", "amount"])
        self.assertEqual(fields.auto_map(["Call Start", "Called Number", "Billsec", "Cost"]),
                         ["date", "number", "seconds", "amount"])


class BillCheckTests(PortalMixin, TestCase):
    def setUp(self):
        world(self)
        self.fr = self.uk.__class__.objects.get(name="France")
        # Cheap Vendor (a client: we send them traffic) carried 10 UK + 4 France messages for us on 3 Nov.
        sent(self.cust_acc, self.v1, self.uk, 10, "0.010")
        sent(self.cust_acc, self.v1, self.fr, 4, "0.020", at=DAY1 + timedelta(hours=1), dest="33612345{:03d}")
        # Not on their bill: refused by us, or another month.
        sent(self.cust_acc, self.v1, self.uk, 3, "0.010", status=M.REFUSED)
        sent(self.cust_acc, self.v1, self.uk, 5, "0.010", at=datetime(2026, 12, 2, tzinfo=UTC))
        self.owner = make_login("boss", self.tenant)
        self.client.force_login(self.owner)

    def upload(self, rows, **kw):
        data = {"purpose": R.BILL, "account": self.v1.pk, "traffic": R.SMS_OUT, "side": R.CLIENT,
                "first_day": "2026-11-01", "last_day": "2026-11-30", "file_time_zone": "UTC",
                "file": csv_file(rows), **kw}
        r = self.client.post("/billing/checks/", data)
        self.assertEqual(r.status_code, 302, getattr(r, "context", None) and r.context["form"].errors)
        return R.objects.latest("pk")

    def test_invoice_by_destination_shows_where_it_differs(self):
        rec = self.upload([["Cheap Vendor invoice November 2026"], [],
                           ["Destination", "Messages", "Rate", "Amount"],
                           ["United Kingdom - Mobile", 12, "0.010", "0.12"],
                           ["France", 4, "0.020", "0.08"],
                           ["Total", 16, "", "0.20"]])
        r = rec.report
        self.assertEqual(rec.mapping, ["destination", "count", "rate", "amount"])
        uk = next(c for c in r["countries"] if c["key"] == "United Kingdom")
        fr = next(c for c in r["countries"] if c["key"] == "France")
        self.assertEqual((uk["file_count"], uk["our_count"], uk["diff_count"], uk["state"]), (12, 10, 2, "differs"))
        self.assertAlmostEqual(uk["diff_amount"], 0.02)
        self.assertEqual(fr["state"], "same")
        self.assertEqual(r["total"]["file_count"], 16)  # the Total line isn't counted twice
        self.assertIn("1 total line", " ".join(r["notes"]))
        page = self.client.get(f"/billing/checks/{rec.pk}/").content.decode()
        self.assertIn("Differs", page)
        self.assertIn("United Kingdom", page)

    def test_cdrs_match_record_by_record(self):
        rows = [["Submit Date", "MSISDN", "Cost", "Message ID"]]
        for i in range(10):
            if i == 4:
                continue  # one of ours missing from their file
            rows.append([(DAY1 + timedelta(minutes=i, seconds=20)).strftime("%d/%m/%Y %H:%M:%S"),
                         f"+44 7700 900{i:03d}", "0.010", f"id{i}"])
        rows.append([(DAY1 + timedelta(minutes=30)).strftime("%d/%m/%Y %H:%M:%S"), "447700900999", "0.010", "extra"])
        rows.append(["15/12/2026 10:00:00", "447700900001", "0.010", "late"])  # outside the period
        for i in range(4):
            rows.append([(DAY1 + timedelta(hours=1, minutes=i)).strftime("%d/%m/%Y %H:%M:%S"), f"33612345{i:03d}",
                         "0.025", f"fr{i}"])  # priced differently
        rec = self.upload(rows)
        rec_r = rec.report["records"]
        self.assertEqual((rec_r["matched"], rec_r["only_file"], rec_r["only_ours"]), (13, 1, 1))
        self.assertEqual(rec_r["only_file_sample"][0]["id"], "extra")
        self.assertEqual(rec_r["only_ours_sample"][0]["number"], "447700900004")
        self.assertEqual(rec_r["price_differs"], 4)
        self.assertAlmostEqual(rec_r["price_gap"], 0.02)
        self.assertIn("1 rows are dated outside", " ".join(rec.report["notes"]))
        self.assertEqual(len(rec.report["days"]), 1)
        csv_text = self.client.get(f"/billing/checks/{rec.pk}/only-one-side.csv").content.decode()
        self.assertIn("Only in the file", csv_text)
        self.assertIn("Only in our records", csv_text)

    def test_wrong_time_zone_is_spotted(self):
        rows = [["Date", "Number"]] + [[(DAY1 + timedelta(hours=3, minutes=i)).isoformat(timespec="seconds")
                                        .replace("+00:00", ""), f"447700900{i:03d}"] for i in range(10)]
        sent(self.cust_acc, self.v1, self.uk, 20, "0.010", at=DAY1 + timedelta(days=1), dest="447701900{:03d}")
        sent(self.cust_acc, self.v1, self.uk, 20, "0.010", at=DAY1 + timedelta(days=2), dest="447702900{:03d}")
        rows += [[(DAY1 + timedelta(days=1, hours=3, minutes=i)).isoformat(timespec="seconds").replace("+00:00", ""),
                  f"447701900{i:03d}"] for i in range(20)]
        rec = self.upload(rows)
        self.assertEqual(rec.report["records"]["shift_hours"], 3)

    def test_changing_columns_and_settings_compares_again(self):
        rec = self.upload([["Dest", "Qty", "Thing"], ["UK", 10, "0.10"], ["France", 4, "0.08"]])
        self.assertNotIn("amount", rec.report["measures"])
        r = self.client.post(f"/billing/checks/{rec.pk}/", {
            "c0-column": "destination", "c1-column": "count", "c2-column": "amount", "purpose": R.BILL,
            "account": self.v1.pk, "traffic": R.SMS_OUT, "side": R.CLIENT, "first_day": "2026-11-01",
            "last_day": "2026-11-30", "file_time_zone": "UTC", "tolerance": "60"})
        self.assertEqual(r.status_code, 302)
        rec.refresh_from_db()
        self.assertEqual(rec.tolerance, 60)
        self.assertEqual(rec.report["total"]["state"], "same")
        self.assertIn("amount", rec.report["measures"])

    def test_supplier_side_counts_what_they_paid_us(self):
        rec = self.upload([["Country", "SMS", "Amount"], ["UK", 10, "0.30"], ["France", 4, "0.12"]],
                          account=self.cust_acc.pk, side=R.SUPPLIER)
        self.assertEqual(rec.report["total"]["state"], "same")

    def test_old_platform_records_by_company(self):
        rows = [["Customer", "Date", "Destination", "Price"]]
        rows += [["Buyer Ltd", "2026-11-03 10:00", "447700900001", "0.030"] for _ in range(14)]
        rows += [["Someone Gone", "2026-11-03 10:00", "447700900001", "0.030"]]
        rec = self.upload(rows, purpose=R.MIGRATION, account="", side=R.SUPPLIER)
        comp = {c["key"]: c for c in rec.report["companies"]}
        self.assertEqual(comp["Buyer Ltd"]["state"], "same")
        self.assertEqual((comp["Someone Gone"]["file_count"], comp["Someone Gone"]["our_count"]), (1, 0))

    def test_a_bill_needs_a_company(self):
        r = self.client.post("/billing/checks/", {"purpose": R.BILL, "account": "", "traffic": R.SMS_OUT,
                                                  "side": R.CLIENT, "first_day": "2026-11-01",
                                                  "last_day": "2026-11-30", "file": csv_file([["a", "b"], [1, 2]])})
        self.assertEqual(r.status_code, 200)
        self.assertIn("Pick the company", r.content.decode())

    def test_voice_cdrs_compare_minutes(self):
        from voice.models import Call
        from inventory.models import BillingGroup, Number
        sup = Account.objects.create(title="Voice Sup", is_supplier=True)
        from core.models import Currency
        g = BillingGroup.objects.create(title="UK DIDs", country=self.uk, supplier=sup, currency=Currency.objects.get(code="GBP"))
        num = Number.objects.create(number="442071234567", billing_group=g)
        for i in range(3):
            Call.objects.create(uuid=f"c{i}", start_stamp=DAY1 + timedelta(minutes=10 * i), number_called="442071234567",
                                number=num, billing_group=g, supplier=sup, billsec=60, billable_seconds=60,
                                due_in=Decimal("0.01"))
        rows = [["Start", "Called", "Duration", "Charge"]] + [
            [(DAY1 + timedelta(minutes=10 * i)).strftime("%Y-%m-%d %H:%M:%S"), "442071234567", "0:01:00", "0.01"]
            for i in range(3)] + [["2026-11-03 12:00:00", "442071234567", "0", "0"]]
        rec = self.upload(rows, account=sup.pk, traffic=R.VOICE, side=R.SUPPLIER)
        self.assertEqual(rec.report["total"]["state"], "same")
        self.assertEqual(rec.report["total"]["file_minutes"], 3)
        self.assertEqual(rec.report["records"]["matched"], 3)
        self.assertIn("1 calls with no duration", " ".join(rec.report["notes"]))

    def test_every_word_on_the_pages_is_explained(self):
        rec = self.upload([["Submit Date", "MSISDN", "Cost"], ["03/11/2026 10:00:20", "447700900000", "0.01"]])
        for url, page in (("/billing/checks/", "reconcile_start"), (f"/billing/checks/{rec.pk}/", "reconcile_check")):
            html = self.client.get(url).content.decode()
            self.assertEqual(missing(html, page), [], url)
        self.assertIn("Check a bill", self.client.get("/").content.decode())

    def test_only_logins_with_money_can_open_it(self):
        member = make_login("ops", self.tenant, role=Profile.ROLE_MEMBER, sections=["customers"])
        self.client.force_login(member)
        self.assertEqual(self.client.get("/billing/checks/").status_code, 403)
        self.assertNotIn("Check a bill", self.client.get("/").content.decode())

    def test_delete_removes_the_file_rows(self):
        rec = self.upload([["Country", "SMS"], ["UK", 10]])
        self.client.post(f"/billing/checks/{rec.pk}/delete/")
        self.assertFalse(R.objects.filter(pk=rec.pk).exists())
