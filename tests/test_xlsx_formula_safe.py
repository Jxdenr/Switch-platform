"""Spreadsheet downloads must keep supplier text out of Excel's formula cells."""
import io
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from django.test import SimpleTestCase
from openpyxl import load_workbook

from core.csvsafe import restore_cell
from inventory import ratecards
from womble import services as womble


class XlsxFormulaSafeTests(SimpleTestCase):
    def assert_no_formulas(self, workbook):
        for sheet in workbook.worksheets:
            for row in sheet.iter_rows():
                for cell in row:
                    self.assertNotEqual(cell.data_type, "f", f"{sheet.title}!{cell.coordinate}")

    def test_womble_client_file_keeps_sms_as_text(self):
        content = '=HYPERLINK("https://example.invalid/","hi")'
        run = SimpleNamespace(seeds=MagicMock())
        run.seeds.select_related.return_value = []
        rows = [["123456", "Example", "Network", "=1+1", content]]
        with patch.object(womble, "client_rows", return_value=rows):
            data = womble.client_file(run)
        book = load_workbook(io.BytesIO(data))
        self.assert_no_formulas(book)
        self.assertEqual(restore_cell(book["Numbers"]["D2"].value), "=1+1")
        self.assertEqual(restore_cell(book["Numbers"]["E2"].value), content)

    def test_rate_card_keeps_network_as_text_and_rate_as_number(self):
        row = {
            "country": "Example", "dial": "44", "mccmnc": "=1+1",
            "currency": "GBP", "rate": Decimal("0.125"), "effective": None,
            "change": "New",
        }
        with patch.object(ratecards, "export_rows", return_value=[row]):
            data = ratecards.to_xlsx(None)
        book = load_workbook(io.BytesIO(data))
        self.assert_no_formulas(book)
        self.assertEqual(restore_cell(book.active["C2"].value), "=1+1")
        self.assertEqual(book.active["E2"].value, 0.125)
        self.assertEqual(book.active["B2"].value, 44)

    def test_full_length_formula_text_is_not_truncated(self):
        content = "=" + "a" * 32766
        run = SimpleNamespace(seeds=MagicMock())
        run.seeds.select_related.return_value = []
        with patch.object(womble, "client_rows", return_value=[["123456", "", "", "", content]]):
            data = womble.client_file(run)
        book = load_workbook(io.BytesIO(data))
        self.assert_no_formulas(book)
        cell = book["Numbers"]["E2"]
        self.assertEqual(cell.data_type, "s")
        self.assertEqual(cell.value, content)
