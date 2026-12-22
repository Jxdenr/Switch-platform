"""Protect spreadsheet exports while preserving numeric and phone values on re-import."""
import csv
import re
from numbers import Number

# Plain signed integers and decimals include phone numbers and negative amounts.
_NUMBER = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)\Z")


def safe_cell(value):
    if value is None:
        return value
    if isinstance(value, Number):
        return str(value)
    text = str(value)
    if text.startswith(("=", "@", "\t", "\r")) or (
            text.startswith(("+", "-")) and not _NUMBER.fullmatch(text)):
        return "'" + text
    return text


def restore_cell(value):
    """Remove our export prefix only when the remainder needs protection."""
    if value.startswith("'") and safe_cell(value[1:]) != value[1:]:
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
