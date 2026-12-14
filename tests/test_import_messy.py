"""Import takes files as people really have them: title lines above the column names, blank rows,
old-style .xls. Problems name the row as it is in their file."""
from django.test import SimpleTestCase

from imports import reader


class HeaderRow(SimpleTestCase):
    def sheet(self, rows):
        return reader._sheet("Rates", rows)

    def test_title_lines_above_the_column_names_are_skipped(self):
        s = self.sheet([["ACME Telecom rate notice"], ["Effective 1 January 2027"], [],
                        ["Country", "Destination", "Price", "Currency"], ["United Kingdom", "Mobile", "0.025", "GBP"]])
        self.assertEqual(s["headers"], ["Country", "Destination", "Price", "Currency"])
        self.assertEqual(s["rows"], [["United Kingdom", "Mobile", "0.025", "GBP"]])
        self.assertEqual(s["skipped_above"], ["ACME Telecom rate notice", "Effective 1 January 2027"])
        self.assertEqual(s["row_numbers"], [5], "problems point at the row in their file")

    def test_unknown_columns_still_found_below_a_one_cell_title(self):
        s = self.sheet([["Our numbers"], ["Foo", "Bar"], ["1", "2"]])
        self.assertEqual(s["headers"], ["Foo", "Bar"])

    def test_normal_files_are_unchanged(self):
        s = self.sheet([["Company", "Type"], ["Acme", "Client"]])
        self.assertEqual((s["headers"], s["rows"]), (["Company", "Type"], [["Acme", "Client"]]))
        self.assertNotIn("row_numbers", s)
        self.assertNotIn("skipped_above", s)

    def test_numbers_row_is_never_taken_as_headers(self):
        s = self.sheet([["Price list"], ["447700900100", "0.01"], ["Number", "Rate"]])
        self.assertEqual(s["headers"], ["Number", "Rate"])


class OldExcel(SimpleTestCase):
    def test_reads_xls(self):
        from pathlib import Path
        path = Path(__file__).parent / "files" / "old_style.xls"  # made with xlwt: title row, then headers
        with open(path, "rb") as f:
            sheets = reader.read(f)
        self.assertEqual(sheets[0]["headers"], ["MSISDN", "Range"])
        self.assertEqual(sheets[0]["rows"], [["447700900501", "UK Mobile 1"]])
        self.assertEqual(sheets[0]["skipped_above"], ["Carrier price list"])

    def test_broken_xls_gets_a_plain_answer(self):
        import io
        f = io.BytesIO(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"junk" * 50)
        f.name = "old.xls"
        with self.assertRaises(reader.FileProblem):
            reader.read(f)
