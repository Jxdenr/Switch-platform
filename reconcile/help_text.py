"""Plain-English explanations for the bill check pages, added to core.help when the app loads."""
from core import help as h

from . import fields
from .models import Reconciliation as R

PAGES = {
    "reconcile_start": h._p(
        "Check a bill",
        "Upload a supplier's or client's bill or CDRs, or your old platform's records, and see where they differ "
        "from what this switch recorded: by country, by day and record by record.",
        [("Bill", "What a company says the traffic was: an invoice with a line per destination, or CDRs."),
         ("CDRs", "Call or message detail records: one line for each SMS or call."),
         ("Supplier side", "Traffic a company sent to us. They pay us for it."),
         ("Client side", "Traffic we passed to a company. We pay them for it.")],
        [("Invoices", "/billing/documents/"), ("Import data", "/import/")]),
    "reconcile_check": h._p(
        "Bill check",
        "The file next to our own records for the same days. Nothing here changes any record or invoice.",
        [("Same", "The file and our records agree."),
         ("Small difference", "Within 1%: usually rounding, or a few records either side of midnight."),
         ("Differs", "More than 1% apart. Open By day and Single records to find where."),
         ("Plus / minus", "A plus means the file shows more than our records; a minus, less.")],
        [("Check another file", "/billing/checks/"), ("Invoices", "/billing/documents/")]),
}

_RESULT = {"Same": "The file and our records agree.",
           "Small difference": "Within 1% of each other: usually rounding, or a few records either side of midnight.",
           "Differs": "More than 1% apart. Look at By day and Single records to find where."}
_COLS = {
    "Country": "Where the SMS or calls went. Worked out from the phone number, or from the file's destination name.",
    "Day": "The day, in the file's time zone.",
    "Company": "The company named on the file's rows, matched to a company here by name.",
    "Count in file": "Messages or calls the file shows.",
    "Our count": "Messages or calls in our records for the same days.",
    "Count difference": "The file's count minus ours.",
    "Minutes in file": "Call minutes the file shows.",
    "Our minutes": "Billed call minutes in our records.",
    "Minutes difference": "The file's minutes minus ours.",
    "Amount in file": "Money the file shows: its amounts, or its rate times the count or minutes.",
    "Our amount": "Money in our records at the rates held on each SMS or call: the same figures our invoices and "
                  "statements use.",
    "Amount difference": "The file's amount minus ours.",
    "Result": "Same, Small difference (within 1%) or Differs.",
    "Time": "When it was sent or the call started, in the file's time zone.",
    "Number": "The number the SMS or call went to.",
    "Their ID": "The file's own ID for the record, to quote to them.",
    "Matched": "Records found on both sides: same number, times close enough.",
    "Only in the file": "In their file, but not in our records.",
    "Only in our records": "In our records, but not in their file.",
    "Priced differently": "Matched records whose amount in the file differs from ours.",
    "Your column": "A column name from the file.", "Example": "The value in that column on the first row.",
    "Read it as": "What that column holds. Pick Not used to ignore it.",
    **_RESULT,
}
TERMS = {
    "reconcile_start": {"Uploaded": "When the file was uploaded.", "File": "The file's name.",
                        "Company": "Whose traffic the file covers.",
                        "Traffic": "Which traffic, and which side of it.", "Period": "The days compared.",
                        "Result": "Same, Small difference (within 1%) or Differs, on the totals.",
                        "Columns needed": "We couldn't tell which columns to read yet. Open it and pick them.",
                        **_RESULT},
    "reconcile_check": _COLS,
}
CONTROLS = {
    "reconcile_start": {"file": "The bill, CDRs or old platform records."},
    "reconcile_check": {"column": "What this column of the file holds.",
                        "sheet": "Which sheet or table of the file to compare.",
                        "tolerance": "How close in time two records must be to count as the same one."},
}
BUTTONS = {
    "reconcile_start": {"Upload and compare": "Read the file and compare it with our records. Nothing is changed.",
                        "Open": "See this check.", "Invoices": "Every invoice and statement.",
                        "Import data": "Bring another platform's setup in."},
    "reconcile_check": {"Compare again": "Compare with the columns and settings as set here.",
                        "Delete check": "Remove this check and the file's rows. Our records are untouched.",
                        "Download records on one side": "A CSV of every record that is only in the file or only in "
                                                        "ours, to send to the other company.",
                        "Check another file": "Upload another file.", "Invoices": "Every invoice and statement."},
}
OPTIONS = {
    "purpose": {R.BILL: "A supplier's or client's invoice or CDRs for one company.",
                R.MIGRATION: "CDRs from the system you're moving from, to prove this switch counts the same "
                             "while traffic moves over."},
    "traffic": {R.SMS_IN: "SMS suppliers sent to numbers we hold.",
                R.SMS_OUT: "Messages suppliers sent through us to phones.",
                R.VOICE: "Calls. Only answered calls are compared, as bills only charge those."},
    "side": {R.SUPPLIER: "What the company sent us, and what they pay us for it.",
             R.CLIENT: "What we passed to the company, and what we pay them for it."},
    "column": {"": "Ignore this column.", **{f.key: f.help for f in fields.FIELDS}},
    "tolerance": {"60": "Records must be within a minute of each other.",
                  "300": "Within 5 minutes. Right for most systems.",
                  "900": "Within 15 minutes, for systems whose clocks drift.",
                  "3600": "Within an hour, for files that only give times roughly."},
}


def register():
    h.PAGES.update(PAGES)
    for table, extra in ((h.TERMS, TERMS), (h.CONTROLS, CONTROLS), (h.BUTTONS, BUTTONS)):
        for page, entries in extra.items():
            table.setdefault(page, {}).update(entries)
    for page in ("reconcile_start", "reconcile_check"):
        h.OPTIONS.setdefault(page, {}).update(OPTIONS)
    h.PICKERS.update({"file_time_zone", "sheet"})
    h._build()
