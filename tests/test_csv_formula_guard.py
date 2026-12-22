"""CSV spreadsheet safety and lossless rate-card exports."""
from decimal import Decimal
from io import StringIO
from unittest.mock import patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import SimpleTestCase, TestCase

from core.csvsafe import csv_writer, restore_cell, safe_cell
from imports import reader
from inventory import ratecards


class CsvSafetyTests(SimpleTestCase):
    def test_text_and_numbers(self):
        for raw in ("=1+1", "@SUM(A1)", "-cmd", "+cmd", "\t=1", "\r=1"):
            with self.subTest(raw=raw):
                self.assertEqual(safe_cell(raw), "'" + raw)
                self.assertEqual(restore_cell(safe_cell(raw)), raw)
        for raw in ("+447700900001", "-0.0150", "12.5", "plain text", "'ordinary"):
            with self.subTest(raw=raw):
                self.assertEqual(safe_cell(raw), raw)
                self.assertEqual(restore_cell(raw), raw)
        self.assertEqual(safe_cell(Decimal("-0.0150")), "-0.0150")

    def test_writer_and_csv_reader_round_trip(self):
        buf = StringIO()
        csv_writer(buf).writerow(["Sender", "=1+1", "+447700900001", "-0.0150"])
        self.assertIn("'=1+1", buf.getvalue())
        sheets = reader.read(SimpleUploadedFile("example.csv", buf.getvalue().encode()))
        self.assertEqual(sheets[0]["headers"], ["Sender", "=1+1", "+447700900001", "-0.0150"])


class RateCardCsvRoundTripTests(TestCase):
    def test_export_import_keeps_rate_and_currency(self):
        call_command("seed_lookups", verbosity=0)
        row = {"country": "United Kingdom", "dial": "44", "mccmnc": "", "currency": "GBP",
               "rate": Decimal("0.01500"), "effective": None, "change": "=example"}
        with patch.object(ratecards, "export_rows", return_value=[row]):
            data = ratecards.to_csv(object())
        self.assertIn("'=example", data)
        sheets = reader.read(SimpleUploadedFile("rates.csv", data.encode()))
        self.assertEqual(sheets[0]["rows"][0][-1], "=example")
        rates, problems = ratecards.read_rows(sheets, currency="GBP")
        self.assertEqual(problems, [])
        self.assertEqual(len(rates), 1)
        self.assertEqual(rates[0][1].name, "United Kingdom")
        self.assertEqual(rates[0][3], Decimal("0.01500"))
