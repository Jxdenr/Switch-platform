"""The import template (one Excel workbook) and the plain-English guide that goes with it."""
from core.csvsafe import safe_xlsx
import csv
import io

from . import kinds as K

# Shown on the guide page and on the template's "Start here" sheet.
STEPS = [
    ("Get your data out of your old platform",
     "Most platforms have an Export, Download or CSV button above each list. Export each of these, if you "
     "have them: your customers or accounts, SMPP users (sometimes called ESMEs or system IDs), SMSCs or "
     "connectors (connections you make to carriers), HTTP endpoints, billing groups or products, numbers "
     "(DIDs, MSISDNs), and rate cards. No export button? Select the table on screen, copy it, and paste "
     "it into the matching sheet of our template."),
    ("Put it in our template, or upload your own files as they are",
     "The easiest way is our Excel template: one sheet for each kind of data, with an explanation on every "
     "column. You don't have to rename your columns, though: upload your own exports and we match columns "
     "like “Company”, “System ID” or “MSISDN” to ours automatically."),
    ("Upload and read the check",
     "Nothing is saved at this point. We check every row and tell you, row by row, anything that is "
     "missing or wrong, in plain English. You can change which of your columns goes where and check again."),
    ("Import",
     "When the check looks right, press Import. Rows with problems are left out, so you can fix them and "
     "upload just those rows again. Running the same file twice doesn't make duplicates."),
    ("Switch each connection over",
     "Imported connections start switched off, so nothing tries to connect early. For each one, the list "
     "after the import says who has to do what: clients point their system at us, carriers allow our IP "
     "address. Switch each connection on when its other side is ready."),
]

TIPS = [
    "Fill the sheets in any order; we import them in the right order (companies first, numbers last).",
    "Other sheets point to a company by its name, exactly as on the Suppliers and clients sheet.",
    "Phone numbers: in Excel, format the number column as Text first, or long numbers turn into 4.47E+11.",
    "Leave a sheet empty if you have nothing for it, or delete it.",
    "Anything already in your portal is left alone unless you choose “Update it” when you upload.",
]


def workbook():
    import openpyxl
    from openpyxl.comments import Comment
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter
    from openpyxl.worksheet.datavalidation import DataValidation

    wb = openpyxl.Workbook()
    start = wb.active
    start.title = "Start here"
    bold, head_fill = Font(bold=True), PatternFill("solid", fgColor="E8EEF4")
    wrap = Alignment(wrap_text=True, vertical="top")
    start["A1"] = "Moving your data onto the switch"
    start["A1"].font = Font(bold=True, size=14)
    r = 3
    for i, (title, text) in enumerate(STEPS, 1):
        start.cell(r, 1, f"{i}. {title}").font = bold
        start.cell(r + 1, 1, text).alignment = wrap
        r += 3
    start.cell(r, 1, "Good to know").font = bold
    for t in TIPS:
        r += 1
        start.cell(r, 1, "• " + t).alignment = wrap
    r += 2
    start.cell(r, 1, "Every column, explained").font = bold
    r += 1
    for j, h in enumerate(["Sheet", "Column", "Needed?", "What it means", "Example"], 1):
        c = start.cell(r, j, h)
        c.font, c.fill = bold, head_fill
    for k in K.KINDS:
        for col in k.cols:
            r += 1
            for j, v in enumerate([k.sheet, col.label, "Yes" if col.required else "Optional", col.help,
                                   col.example], 1):
                start.cell(r, j, v).alignment = wrap
    for letter, width in zip("ABCDE", (24, 24, 10, 70, 28)):
        start.column_dimensions[letter].width = width

    for k in K.KINDS:
        ws = wb.create_sheet(k.sheet[:31])
        for j, col in enumerate(k.cols, 1):
            c = ws.cell(1, j, col.label + (" *" if col.required else ""))
            c.font, c.fill = bold, head_fill
            c.comment = Comment(f"{'Needed. ' if col.required else ''}{col.help}"
                                f"{' Example: ' + col.example if col.example else ''}", "Switch")
            letter = get_column_letter(j)
            ws.column_dimensions[letter].width = max(14, min(36, len(col.label) + 6))
            if col.key in ("number", "username", "password", "port"):
                for row in range(2, 2002):
                    ws.cell(row, j).number_format = "@"  # keep long numbers and leading zeros as typed
            if col.choices:
                dv = DataValidation(type="list", formula1='"' + ",".join(col.choices) + '"', allow_blank=True)
                dv.error, dv.errorTitle = "Pick one of the listed values.", col.label
                dv.add(f"{letter}2:{letter}5000")
                ws.add_data_validation(dv)
        ws.freeze_panes = "A2"
    out = io.BytesIO()
    safe_xlsx(wb).save(out)
    return out.getvalue()


def csv_for(kind):
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow([c.label for c in kind.cols])
    return out.getvalue()
