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

    def csv_round_trip(self, **kw):
        out = io.StringIO()
        w = csv_writer(out, **kw)
        w.writerow(["Value " + str(i) for i in range(len(VALUES))])
        w.writerow(VALUES)
        return self.read_back("card.csv", out.getvalue().encode())

    def test_csv_download_reads_back_as_typed(self):
        # Several cells starting with ' used to make the sniffer take ' for the quote (#417).
        self.assertEqual(self.csv_round_trip(), VALUES)

    def test_semicolon_csv_with_apostrophe_cells(self):
        self.assertEqual(self.csv_round_trip(delimiter=";"), VALUES)

    def test_quoted_commas_still_read(self):
        raw = b'Network,Note\n"Example, Ltd","a ""quoted"" note"\n'
        self.assertEqual(self.read_back("card.csv", raw), ["Example, Ltd", 'a "quoted" note'])
