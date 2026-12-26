"""Read an uploaded file into sheets of plain text cells.

Takes what people actually have: Excel (.xlsx, old .xls), CSV or other text tables, Word documents
with tables (.docx), Apple Numbers (.numbers) and OpenDocument / LibreOffice sheets (.ods)."""
from core.csvsafe import restore_cell
import csv
import io
import zipfile
from xml.etree import ElementTree as ET
from datetime import date, datetime
from decimal import Decimal

from . import kinds as K

MAX_BYTES = 15 * 1024 * 1024
MAX_UNPACKED = 200 * 1024 * 1024
MAX_RATIO = 500
MAX_ROWS = 250_000
SKIP_SHEETS = {K.norm("Start here"), K.norm("How to fill it in"), K.norm("Read me"), K.norm("Instructions")}


class FileProblem(ValueError):
    pass


def cell(v):
    if v is None:
        return ""
    if isinstance(v, bool):
        return "Yes" if v else "No"
    if isinstance(v, float):
        if v.is_integer():
            return str(int(v))
        return format(Decimal(repr(v)).normalize(), "f")
    if isinstance(v, (datetime, date)):
        return v.isoformat()
    if isinstance(v, str):
        # Our own downloads (CSV and Excel) put one apostrophe before formula-like text (core.csvsafe):
        # take it off again on every kind of upload, once (#415).
        return restore_cell(v.strip())
    return str(v).strip()


HEADER_SEARCH = 25  # rows from the top we look through for the column names


def _known_headers(row):
    """How many cells in this row are column names we recognise, for the best-matching kind of sheet."""
    best = 0
    for k in K.KINDS:
        best = max(best, len({K.match_column(k, c) for c in row if c} - {""}))
    return best


def _numberish(c):
    t = c.replace(",", "").replace(" ", "").lstrip("+$£€").rstrip("%")
    try:
        float(t)
        return True
    except ValueError:
        return False


def _looks_like_headers(row):
    filled = [c for c in row if c]
    return len(filled) >= 2 and sum(not _numberish(c) for c in filled) >= len(filled) * 0.6


def header_row(rows):
    """Which row holds the column names. Usually the first, but exports and rate notices often start
    with a title, a company name, an "effective from" line or a logo row. We pick the row (in the top
    25) that has the most column names we recognise; failing that, the first row that looks like
    names (two or more cells, mostly words), not a one-cell title."""
    top = rows[:HEADER_SEARCH]
    scores = [_known_headers(r) for r in top]
    best = max(range(len(top)), key=lambda i: (scores[i], -i))
    if scores[best] >= 2 and scores[best] > scores[0]:
        return best
    if _looks_like_headers(rows[0]) or len([c for c in rows[0] if c]) >= 2:
        return 0
    return next((i for i, r in enumerate(top) if _looks_like_headers(r)), 0)


def _sheet(name, rows):
    numbered = [(n, [cell(c) for c in r]) for n, r in enumerate(rows, start=1)]
    numbered = [(n, r) for n, r in numbered if any(c for c in r)]
    if not numbered:
        return None
    h = header_row([r for _, r in numbered])
    above = [" ".join(c for c in r if c) for _, r in numbered[:h]]
    headers = numbered[h][1]
    width = max((i + 1 for i, x in enumerate(headers) if x), default=0)
    body = numbered[h + 1:]
    data = [(r + [""] * width)[:width] for _, r in body]
    out = {"name": name[:60], "headers": headers[:width], "rows": data}
    numbers = [n for n, _ in body]
    if numbers != list(range(2, len(numbers) + 2)):
        out["row_numbers"] = numbers  # the rows as the person sees them in their file, for problem reports
    if above:
        out["skipped_above"] = [a[:120] for a in above[:5]]
    return out


def read_limited(upload):
    raw = upload.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise FileProblem("That file is bigger than 15 MB. Split it into a few smaller files and upload each one.")
    return raw


def _member(archive, name, limit):
    with archive.open(name) as source:
        data = source.read(limit + 1)
    if len(data) > limit:
        raise FileProblem("That file expands too far. Split it into smaller files.")
    return data


def _check_archive(raw, *, numbers=False, budget=None):
    """Check all entries before handing the file to a document parser."""
    remaining = MAX_UNPACKED if budget is None else budget
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            for item in archive.infolist():
                remaining -= item.file_size
                if remaining < 0:
                    raise FileProblem("That file expands to more than 200 MB. Split it into smaller files.")
                if item.file_size > MAX_RATIO * item.compress_size:
                    raise FileProblem("That file is too heavily compressed. Save the table as CSV and try again.")
            # Older Numbers files contain a second archive of table data.
            if numbers and "Index.zip" in archive.namelist():
                index = _member(archive, "Index.zip", MAX_BYTES)
                _check_archive(index, budget=remaining)
    except (zipfile.BadZipFile, RuntimeError, OSError, EOFError) as exc:
        raise FileProblem("We couldn't open that file. Save it again as a spreadsheet or CSV.") from exc


def _xml_root(raw, name):
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        return ET.fromstring(_member(archive, name, MAX_UNPACKED))


def read(upload):
    name = getattr(upload, "name", "file") or "file"
    raw = read_limited(upload)
    low = name.lower()
    kind = _kind(low, raw)
    if kind in ("xlsx", "docx", "ods", "numbers"):
        _check_archive(raw, numbers=kind == "numbers")
    if kind == "xlsx":
        sheets = _xlsx(raw)
    elif kind == "xls":
        sheets = _xls(raw)
    elif kind == "docx":
        sheets = _docx(raw, name)
    elif kind == "ods":
        sheets = _ods(raw)
    elif kind == "numbers":
        sheets = _numbers(raw)
    elif kind == "pdf":
        raise FileProblem("We can't read tables out of a PDF reliably. If you have the file it was made from "
                          "(Excel, Word, Numbers or CSV), upload that instead.")
    elif kind == "doc":
        raise FileProblem("That looks like an old Word document (.doc). Open it in Word and save it as .docx, "
                          "then upload that.")
    elif kind == "image":
        raise FileProblem("That's a picture, not a table. Upload the spreadsheet or document it came from.")
    else:
        sheets = _csv(raw, name)
    sheets = [s for s in sheets if s and K.norm(s["name"]) not in SKIP_SHEETS]
    if not sheets:
        raise FileProblem("We couldn't find any rows in that file. The first row should be the column names, "
                          "with one record on each row below it.")
    if sum(len(s["rows"]) for s in sheets) > MAX_ROWS:
        raise FileProblem(f"That file has more than {MAX_ROWS:,} rows. Split it into smaller files.")
    return sheets


def _kind(low, raw):
    """What sort of file this is, by its name and, when the name doesn't say, by its first bytes."""
    by_name = {".xlsx": "xlsx", ".xlsm": "xlsx", ".xls": "xls", ".docx": "docx", ".docm": "docx", ".doc": "doc",
               ".ods": "ods", ".numbers": "numbers", ".pdf": "pdf", ".png": "image", ".jpg": "image",
               ".jpeg": "image", ".gif": "image", ".heic": "image", ".webp": "image"}
    for ext, kind in by_name.items():
        if low.endswith(ext):
            if kind == "doc" and raw[:2] == b"PK":
                return "docx"  # a .docx someone renamed
            if kind in ("xls", "doc") and raw[:2] == b"PK":
                return "xlsx" if kind == "xls" else "docx"
            return kind
    if raw[:5] == b"%PDF-":
        return "pdf"
    if raw[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
        return "xls"
    if raw[:2] == b"PK":
        try:
            names = set(zipfile.ZipFile(io.BytesIO(raw)).namelist())
        except zipfile.BadZipFile:
            return "csv"
        if "word/document.xml" in names:
            return "docx"
        if "content.xml" in names:
            return "ods"
        if any(n.startswith("Index/") or n == "Index.zip" for n in names):
            return "numbers"
        return "xlsx"
    return "csv"


def _xlsx(raw):
    import openpyxl
    try:
        wb = openpyxl.load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
    except Exception:
        raise FileProblem("We couldn't open that Excel file. Save it again as .xlsx or .csv and upload it.")
    out = []
    for ws in wb.worksheets:
        out.append(_sheet(ws.title, ws.iter_rows(values_only=True)))
    wb.close()
    return out


def _xls(raw):
    """Old-style Excel (.xls, Excel 97-2003): still what many carriers' systems export rate decks in."""
    import xlrd
    try:
        book = xlrd.open_workbook(file_contents=raw)
    except Exception:
        raise FileProblem("We couldn't open that old-style Excel file (.xls). Open it in Excel or Google Sheets, "
                          "save it as .xlsx or .csv, and upload that.")
    out = []
    for sh in book.sheets():
        rows = []
        for r in range(sh.nrows):
            row = []
            for c in range(sh.ncols):
                v, t = sh.cell_value(r, c), sh.cell_type(r, c)
                if t == xlrd.XL_CELL_DATE:
                    try:
                        v = xlrd.xldate.xldate_as_datetime(v, book.datemode)
                    except Exception:
                        pass
                elif t == xlrd.XL_CELL_BOOLEAN:
                    v = bool(v)
                row.append(v)
            rows.append(row)
        out.append(_sheet(sh.name, rows))
    return out


def _csv(raw, name):
    for enc in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    sample = text[:20000]
    try:
        delimiter = csv.Sniffer().sniff(sample, delimiters=",;\t|").delimiter
    except csv.Error:
        delimiter = ","
    # Only the delimiter is guessed. The quote is always " (what every spreadsheet writes): the sniffer
    # can take a ' for a quote when several cells start with one, as our own downloads write (#417).
    rows = list(csv.reader(io.StringIO(text), delimiter=delimiter, quotechar='"'))
    stem = name.rsplit("/", 1)[-1].rsplit(".", 1)[0]
    return [_sheet(stem, rows)]


W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def _docx(raw, name):
    """Word document: every table becomes a sheet. Text outside tables (letters, notes) is ignored."""
    try:
        root = _xml_root(raw, "word/document.xml")
    except Exception:
        raise FileProblem("We couldn't open that Word document. Save it again as .docx and upload it.")
    stem = name.rsplit("/", 1)[-1].rsplit(".", 1)[0]
    out = []
    tables = [t for t in root.iter(W + "tbl") if not any(p.tag == W + "tc" for p in _parents(root, t))]
    for i, tbl in enumerate(tables, 1):
        rows = []
        for tr in tbl.findall(W + "tr"):
            row = []
            for tc in tr.findall(W + "tc"):
                text = "\n".join("".join(t.text or "" for t in p.iter(W + "t")) for p in tc.findall(W + "p"))
                span = tc.find(f"{W}tcPr/{W}gridSpan")
                row.append(text.strip())
                if span is not None:
                    row.extend([""] * (int(span.get(W + "val", "1")) - 1))
            rows.append(row)
        out.append(_sheet(stem if len(tables) == 1 else f"{stem} table {i}", rows))
    if not out:
        raise FileProblem("That Word document has no tables in it. Put the records in a table (one row each, "
                          "column names in the first row) or upload them as a spreadsheet.")
    return out


def _parents(root, target):
    """Tables nested inside a table cell belong to that table; only top-level tables are read."""
    path = []

    def walk(node):
        for child in node:
            if child is target:
                return True
            path.append(child)
            if walk(child):
                return True
            path.pop()
        return False
    walk(root)
    return path


T = "{urn:oasis:names:tc:opendocument:xmlns:table:1.0}"
O = "{urn:oasis:names:tc:opendocument:xmlns:office:1.0}"
TX = "{urn:oasis:names:tc:opendocument:xmlns:text:1.0}"


def _ods(raw):
    """OpenDocument spreadsheet (LibreOffice, and what Google Sheets / Numbers can export)."""
    try:
        root = _xml_root(raw, "content.xml")
    except Exception:
        raise FileProblem("We couldn't open that spreadsheet (.ods). Save it again as .xlsx or .csv and upload it.")
    out = []
    for table in root.iter(T + "table"):
        rows = []
        for tr in table.iter(T + "table-row"):
            row = []
            for tc in tr:
                if tc.tag not in (T + "table-cell", T + "covered-table-cell"):
                    continue
                kind = tc.get(O + "value-type")
                if kind in ("float", "percentage", "currency"):
                    v = tc.get(O + "value")
                elif kind == "date":
                    v = tc.get(O + "date-value")
                elif kind == "boolean":
                    v = "Yes" if tc.get(O + "boolean-value") == "true" else "No"
                else:
                    v = "\n".join("".join(p.itertext()) for p in tc.findall(TX + "p"))
                repeat = min(int(tc.get(T + "number-columns-repeated", "1")), 200)
                row.extend([v or ""] * repeat)
            while row and row[-1] == "":
                row.pop()  # LibreOffice pads rows out to the last column with one "repeated" empty cell
            repeat = min(int(tr.get(T + "number-rows-repeated", "1")), 1 if not row else 10000)
            rows.extend([row] * repeat)
        out.append(_sheet(table.get(T + "name", "Sheet"), rows))
    return out


def _numbers(raw):
    """Apple Numbers. Each table on each sheet becomes a sheet of its own."""
    import tempfile
    try:
        from numbers_parser import Document
    except ImportError:
        raise FileProblem("We can't read Apple Numbers files on this server yet. In Numbers choose "
                          "File > Export To > Excel, and upload that.")
    with tempfile.NamedTemporaryFile(suffix=".numbers") as f:
        f.write(raw)
        f.flush()
        try:
            doc = Document(f.name)
        except Exception:
            raise FileProblem("We couldn't open that Numbers file. In Numbers choose File > Export To > Excel, "
                              "and upload that.")
        out = []
        for sheet in doc.sheets:
            for table in sheet.tables:
                rows = [[c.value for c in r] for r in table.iter_rows()]
                label = sheet.name if len(sheet.tables) == 1 else f"{sheet.name} {table.name}"
                out.append(_sheet(label, rows))
    return out
