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


def _sheet(name, rows):
    rows = [[cell(c) for c in r] for r in rows]
    rows = [r for r in rows if any(c for c in r)]
    if not rows:
        return None
    headers = rows[0]
    width = max((i + 1 for i, h in enumerate(headers) if h), default=0)
    data = [(r + [""] * width)[:width] for r in rows[1:]]
    return {"name": name[:60], "headers": headers[:width], "rows": data}


def read(upload):
    name = getattr(upload, "name", "file") or "file"
    raw = upload.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise FileProblem("That file is bigger than 15 MB. Split it into a few smaller files and upload each one.")
    low = name.lower()
    if low.endswith((".xlsx", ".xlsm")) or raw[:2] == b"PK":
        sheets = _xlsx(raw)
    elif low.endswith(".xls"):
        raise FileProblem("That's an old-style Excel file (.xls). Open it in Excel or Google Sheets and save it "
                          "as .xlsx or .csv, then upload that.")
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
