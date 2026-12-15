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


def _zip(files):
    import io
    import zipfile
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, data in files.items():
            z.writestr(name, data)
    return buf.getvalue()


def _upload(raw, name):
    import io
    f = io.BytesIO(raw)
    f.name = name
    return f


class OtherFileTypes(SimpleTestCase):
    """People send what they have: Word tables, Apple Numbers, LibreOffice sheets."""

    def docx(self, body):
        w = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
        return _zip({"[Content_Types].xml": "<Types/>",
                     "word/document.xml": f'<w:document {w}><w:body>{body}</w:body></w:document>'})

    @staticmethod
    def table(rows):
        cells = lambda r: "".join(f"<w:tc><w:p><w:r><w:t>{c}</w:t></w:r></w:p></w:tc>" for c in r)
        return "<w:tbl>" + "".join(f"<w:tr>{cells(r)}</w:tr>" for r in rows) + "</w:tbl>"

    def test_reads_tables_in_a_word_document_and_ignores_the_letter_around_them(self):
        body = ("<w:p><w:r><w:t>Dear partner, our new rates are below.</w:t></w:r></w:p>"
                + self.table([["Country", "Price"], ["United Kingdom", "0.025"], ["France", "0.04"]])
                + self.table([["Company", "Type"], ["Acme", "Client"]]))
        sheets = reader.read(_upload(self.docx(body), "Rates Jan.docx"))
        self.assertEqual([s["name"] for s in sheets], ["Rates Jan table 1", "Rates Jan table 2"])
        self.assertEqual(sheets[0]["headers"], ["Country", "Price"])
        self.assertEqual(sheets[0]["rows"], [["United Kingdom", "0.025"], ["France", "0.04"]])
        self.assertEqual(sheets[1]["rows"], [["Acme", "Client"]])

    def test_word_document_without_tables_gets_a_plain_answer(self):
        body = "<w:p><w:r><w:t>Just a letter</w:t></w:r></w:p>"
        with self.assertRaisesMessage(reader.FileProblem, "no tables"):
            reader.read(_upload(self.docx(body), "letter.docx"))

    def test_reads_an_ods_sheet_with_repeated_cells(self):
        t = "urn:oasis:names:tc:opendocument:xmlns:table:1.0"
        o = "urn:oasis:names:tc:opendocument:xmlns:office:1.0"
        x = "urn:oasis:names:tc:opendocument:xmlns:text:1.0"
        txt = lambda v: f'<table:table-cell office:value-type="string"><text:p>{v}</text:p></table:table-cell>'
        num = lambda v: f'<table:table-cell office:value-type="float" office:value="{v}"><text:p>{v}</text:p></table:table-cell>'
        pad = '<table:table-cell table:number-columns-repeated="1020"/>'
        rows = (f"<table:table-row>{txt('Number')}{txt('Rate')}{pad}</table:table-row>"
                f"<table:table-row>{num('447700900600')}{num('0.012')}{pad}</table:table-row>"
                '<table:table-row table:number-rows-repeated="1048000"><table:table-cell/></table:table-row>')
        content = (f'<office:document-content xmlns:office="{o}" xmlns:table="{t}" xmlns:text="{x}">'
                   f'<office:body><office:spreadsheet><table:table table:name="Numbers">{rows}'
                   '</table:table></office:spreadsheet></office:body></office:document-content>')
        raw = _zip({"mimetype": "application/vnd.oasis.opendocument.spreadsheet", "content.xml": content})
        sheets = reader.read(_upload(raw, "numbers.ods"))
        self.assertEqual(sheets[0]["name"], "Numbers")
        self.assertEqual(sheets[0]["headers"], ["Number", "Rate"])
        self.assertEqual(sheets[0]["rows"], [["447700900600", "0.012"]])

    def test_reads_apple_numbers(self):
        import tempfile
        from numbers_parser import Document
        doc = Document()
        table = doc.sheets[0].tables[0]
        for r, row in enumerate([["Company", "Type"], ["Acme Telecom", "Supplier"]]):
            for c, v in enumerate(row):
                table.write(r, c, v)
        with tempfile.NamedTemporaryFile(suffix=".numbers") as f:
            doc.save(f.name)
            raw = open(f.name, "rb").read()
        sheets = reader.read(_upload(raw, "companies.numbers"))
        self.assertEqual(sheets[0]["headers"], ["Company", "Type"])
        self.assertEqual(sheets[0]["rows"], [["Acme Telecom", "Supplier"]])

    def test_files_we_cannot_read_say_what_to_do(self):
        for raw, name, words in [(b"%PDF-1.7 ...", "rates.pdf", "PDF"), (b"\x89PNG....", "shot.png", "picture"),
                                 (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"x" * 100, "old.doc", ".docx")]:
            with self.assertRaisesMessage(reader.FileProblem, words):
                reader.read(_upload(raw, name))

    def test_tab_and_semicolon_text_files_still_read(self):
        sheets = reader.read(_upload(b"Country;Price\nFrance;0,04\n", "rates.txt"))
        self.assertEqual(sheets[0]["headers"], ["Country", "Price"])
