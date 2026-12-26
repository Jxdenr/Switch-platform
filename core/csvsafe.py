"""Protect spreadsheet exports while preserving numeric and phone values on re-import."""
import csv
import re
from numbers import Number

# Plain signed integers and decimals include phone numbers and negative amounts.
_NUMBER = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)\Z")


def _formula_like(text):
    return text.startswith(("=", "@", "\t", "\r")) or (
        text.startswith(("+", "-")) and not _NUMBER.fullmatch(text))


def safe_cell(value):
    """One apostrophe in front of a formula-like value, also when the value already starts with
    apostrophes before it ("'=x" -> "''=x"), so restore_cell can always undo exactly one."""
    if value is None:
        return value
    if isinstance(value, Number):
        return str(value)
    text = str(value)
    return "'" + text if _formula_like(text.lstrip("'")) else text


def restore_cell(value):
    """Undo safe_cell: remove exactly one leading apostrophe, only in front of a formula-like value."""
    if isinstance(value, str) and value.startswith("'") and _formula_like(value.lstrip("'")):
        return value[1:]
    return value


class _SafeWriter:
    def __init__(self, stream, **kwargs):
        self.writer = csv.writer(stream, **kwargs)

    def writerow(self, row):
        return self.writer.writerow([safe_cell(cell) for cell in row])

    def writerows(self, rows):
        return self.writer.writerows([safe_cell(cell) for cell in row] for row in rows)


def csv_writer(stream, **kwargs):
    return _SafeWriter(stream, **kwargs)


def safe_xlsx(workbook):
    """Escape string cells before saving a workbook. Leave numbers and dates unchanged."""
    for sheet in workbook.worksheets:
        for row in sheet.iter_rows():
            for cell in row:
                if isinstance(cell.value, str):
                    value = cell.value
                    escaped = safe_cell(value)
                    if len(escaped) > 32767:
                        # Excel's cell limit leaves no room for the prefix. Store the
                        # original as an explicit string so it cannot become a formula.
                        cell.data_type = "s"
                    else:
                        cell.value = escaped
    return workbook
