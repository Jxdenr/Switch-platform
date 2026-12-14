"""Read an uploaded Excel or CSV file into sheets of plain text cells."""
import csv
import io
from datetime import date, datetime
from decimal import Decimal

from . import kinds as K

MAX_BYTES = 15 * 1024 * 1024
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


def read(upload):
    name = getattr(upload, "name", "file") or "file"
    raw = upload.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise FileProblem("That file is bigger than 15 MB. Split it into a few smaller files and upload each one.")
    low = name.lower()
    if low.endswith((".xlsx", ".xlsm")) or raw[:2] == b"PK":
        sheets = _xlsx(raw)
    elif low.endswith(".xls") or raw[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
        sheets = _xls(raw)
    else:
        sheets = _csv(raw, name)
    sheets = [s for s in sheets if s and K.norm(s["name"]) not in SKIP_SHEETS]
    if not sheets:
        raise FileProblem("We couldn't find any rows in that file. The first row should be the column names, "
                          "with one record on each row below it.")
    if sum(len(s["rows"]) for s in sheets) > MAX_ROWS:
        raise FileProblem(f"That file has more than {MAX_ROWS:,} rows. Split it into smaller files.")
    return sheets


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
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel
    rows = list(csv.reader(io.StringIO(text), dialect))
    stem = name.rsplit("/", 1)[-1].rsplit(".", 1)[0]
    return [_sheet(stem, rows)]
