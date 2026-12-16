"""Plain-English explanations for the import pages, added to core.help when the app loads."""
from core import help as h

from . import kinds as K

PAGES = {
    "import_start": h._p(
        "Import data",
        "Bring a whole company's setup in at once: suppliers, clients, logins, connections, billing groups, "
        "numbers and prices. Upload a file, read the check, then import.",
        [("Check", "We try every row without saving anything and list what would be added and what is wrong."),
         ("Already there", "Something in your portal with the same name, login or number.")],
        [("Step-by-step guide", "/import/guide/"), ("Download the Excel template", "/import/template.xlsx")]),
    "import_check": h._p(
        "Check before importing",
        "Nothing has been saved yet. Read what would be added, fix any problems, then press Import.",
        [("New", "Not in your portal yet: will be added."),
         ("Updated", "Already in your portal: its details will be replaced with the file's."),
         ("Already there", "Already in your portal: left exactly as it is."),
         ("Problems", "Rows that can't be imported as they are. They are left out; the reason is listed below.")]),
    "import_done": h._p(
        "Import finished",
        "These rows are now in your portal. Rows with problems were left out: fix them and upload just those "
        "rows again. Switch each connection on when its other side is ready.",
        [("Already there", "Was in your portal before, left as it was."),
         ("Switching connections over", "Who has to do what before each imported connection carries traffic.")],
        [("Suppliers", "/suppliers/"), ("Clients", "/clients/"), ("Bind status", "/binds/")]),
    "import_guide": h._p(
        "How to move your data",
        "Steps for getting data out of an old platform and into this one. Print it or send the link to "
        "whoever does the export.",
        [], [("Import data", "/import/")]),
}

TERMS = {
    "import_start": {
        "Uploaded": "When the file was uploaded.", "File": "The name of the file uploaded.",
        "Rows": "How many rows the file had, across every sheet.", "Status": "Checked: not imported yet. "
        "Imported: saved into your portal.", "Result": "What was added, and how many rows had problems.",
        "By": "Who uploaded it.",
    },
    "import_check": {
        "Your column": "A column name from your file.", "Example": "The value in that column on the first row.",
        "Import it as": "Which of our fields that column fills. Choose Don't import to ignore it.",
        "What it means": "The explanation of the field it fills.",
        "What": "The kind of data.", "New": "Not in your portal yet: will be added.",
        "Updated": "Already in your portal: its details will be replaced with the file's.",
        "Already there": "Already in your portal: left exactly as it is.",
        "Problems": "Rows that can't be imported as they are. They are left out.",
        "Sheet": "The sheet (or file) the row is on.", "Row": "The row number, as Excel shows it.",
        "Problem": "What is wrong and how to fix it.", "Company": "The company the connection belongs to.",
        "Connection": "The login, server or web address that was imported.",
        "What has to happen": "Who needs to do what before this connection can carry traffic.",
        "Column": "Our field.", "Needed": "Yes: every row needs it. Optional: can be blank.",
        "Imported": "Saved into your portal.", "Checked": "Checked, not imported yet.",
        "Numbers, inside those billing groups": "The numbers in this import. They belong to the billing groups "
        "on the line above: one import, not two separate things.",
        "Numbers in each billing group": "How many numbers went into each billing group in this import.",
        "Billing group": "The number range the numbers belong to.", "Supplier": "Who the range comes from.",
        "Country": "Where the numbers are.",
        "Group is": "New: this import made the billing group. Updated: its details were replaced. Already "
        "there / Already in your portal: the group existed before and was left as it was.",
        "Numbers added": "Numbers this import put into the group that weren't on the switch before.",
        "Numbers updated": "Numbers that were already yours and were moved into this group or given new details.",
        "Numbers already there": "Numbers already in your portal, left exactly as they were.",
    },
    "import_guide": {"Column": "The column name in our template.", "Needed": "Yes: every row needs it. "
                     "Optional: can be blank.", "What it means": "What to put in it.",
                     "Example": "A typical value."},
}

CONTROLS = {
    "import_start": {
        "file": "Your Excel (.xlsx) or CSV file: our template, or your old platform's own exports.",
        "existing": "What to do when a row matches something already in your portal.",
        "connections": "Whether imported connections start switched off or as the file says.",
    },
    "import_check": {
        "kind": "What this sheet holds. Change it if we guessed wrong.",
        "column": "Which of our fields this column fills.",
        "existing": "What to do when a row matches something already in your portal.",
        "connections": "Whether imported connections start switched off or as the file says.",
    },
}

EXISTING = {"skip": "Leave it exactly as it is and skip the row. Safe to re-run the same file.",
            "update": "Replace its details with the file's values. Nothing is deleted."}
CONNECTIONS = {"off": "Every imported login and connection starts switched off, so nothing connects or "
                      "alerts until you switch it on.",
               "file": "Use each row's On column (Yes or No). Blank = on."}


def _column_options():
    out = {"": "Ignore this column."}
    for k in K.KINDS:
        for c in k.cols:
            out.setdefault(c.key, c.help)
    return out


BUTTONS = {
    "import_start": {
        "Download the Excel template": "One workbook with a sheet for each kind of data, every column explained.",
        "Step-by-step guide": "How to get data out of an old platform and upload it. Printable.",
        "Upload and check": "Read the file and check every row. Nothing is saved yet.",
        "Open": "See this import's check or result.",
    },
    "import_check": {
        "Check again": "Re-check with the sheets and columns as set above. Nothing is saved.",
        "Import N rows": "Save every row without a problem into your portal. Rows with problems are left out.",
        "Delete": "Throw this upload away. Nothing in your portal changes.",
        "Start another import": "Upload another file.", "Import data": "Back to the import page.",
        "Fix and upload again": "Back to the upload page to send a corrected file.",
    },
    "import_guide": {
        "Download the Excel template": "One workbook with a sheet for each kind of data, every column explained.",
        "Print this guide": "Print it or save it as a PDF to send to someone.",
        "Import data": "Go to the upload page.",
    },
}


def register():
    h.PAGES.update(PAGES)
    for table, extra in ((h.TERMS, TERMS), (h.CONTROLS, CONTROLS), (h.BUTTONS, BUTTONS)):
        for page, entries in extra.items():
            table.setdefault(page, {}).update(entries)
    kinds = {"": "Don't import this sheet.", **{k.key: k.label for k in K.KINDS}}
    for page in ("import_start", "import_check"):
        h.OPTIONS.setdefault(page, {}).update({"existing": EXISTING, "connections": CONNECTIONS,
                                              "kind": kinds, "column": _column_options()})
    h._build()
