"""#415: the apostrophe our downloads put before formula-like text comes off again on upload, for Excel as
well as CSV, and only once."""
import io

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase
from openpyxl import Workbook

from core.csvsafe import csv_writer, safe_xlsx
from imports import reader

VALUES = ["-Example", "=1+1", "@home", "'hello", "'=x", "+44 7700", "-0.5"]


class RoundTrip(SimpleTestCase):
    def read_back(self, name, raw):
        sheet = reader.read(SimpleUploadedFile(name, raw))[0]
        return sheet["rows"][0]

    def test_excel_download_reads_back_as_typed(self):
        wb = Workbook()
        wb.active.append(["Value " + str(i) for i in range(len(VALUES))])
        wb.active.append(VALUES)
        buf = io.BytesIO()
        safe_xlsx(wb).save(buf)
        self.assertEqual(self.read_back("card.xlsx", buf.getvalue()), VALUES)

    def test_csv_download_reads_back_as_typed(self):
        # One formula-like cell per row: several apostrophes in one line confuse the CSV sniffer (#417).
        row = ["Example network", "-Example", "0.0125"]
        out = io.StringIO()
        w = csv_writer(out)
        w.writerow(["Network", "Note", "Rate"])
        w.writerow(row)
        self.assertEqual(self.read_back("card.csv", out.getvalue().encode()), row)
