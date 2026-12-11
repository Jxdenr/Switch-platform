"""Build the supplier and client interconnect forms as Word documents (.docx).

    python3 scripts/interconnect/make_docx.py OUT_DIR --company "Konekta Tel Ltd" \
        --billing "Name|email|phone" --noc "Name|email|phone"

Word because counterparties expect a document they can type into, in Word, Google Docs, Pages or
LibreOffice. Each form is one page: Our details (filled in), then Your details as tables with an
empty cell to type in. read_docx() reads a returned form back into the same field names as the PDF.
"""
import argparse
import pathlib
import sys

from docx import Document
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import spec  # noqa: E402

ACCENT, MUTED, LABEL_BG = RGBColor(0x1F, 0x4E, 0x79), RGBColor(0x5B, 0x66, 0x75), "EEF3F8"
CONTACT_COLS = ("Name", "Email", "Phone / WhatsApp")


def shade(cell, fill):
    pr = cell._tc.get_or_add_tcPr()
    s = OxmlElement("w:shd")
    s.set(qn("w:val"), "clear")
    s.set(qn("w:color"), "auto")
    s.set(qn("w:fill"), fill)
    pr.append(s)


def write(cell, text, bold=False, size=10, color=None, help_text=""):
    p = cell.paragraphs[0]
    p.paragraph_format.space_after = Pt(0)
    r = p.add_run(text)
    r.bold, r.font.size = bold, Pt(size)
    if color:
        r.font.color.rgb = color
    if help_text:
        h = cell.add_paragraph()
        h.paragraph_format.space_after = Pt(0)
        hr = h.add_run(help_text)
        hr.font.size, hr.font.color.rgb = Pt(8), MUTED


def heading(doc, text, size=12):
    p = doc.add_paragraph()
    p.paragraph_format.space_before, p.paragraph_format.space_after = Pt(10), Pt(4)
    p.paragraph_format.keep_with_next = True
    r = p.add_run(text)
    r.bold, r.font.size, r.font.color.rgb = True, Pt(size), ACCENT


def table(doc, ncols, widths):
    t = doc.add_table(rows=0, cols=ncols)
    t.style = "Table Grid"
    t.alignment = WD_TABLE_ALIGNMENT.LEFT
    t.autofit = False
    for i, w in enumerate(widths):
        t.columns[i].width = Cm(w)
    return t


def fields_of(items):
    """Your-details items grouped: ('contact', prefix, title) or ('fields', title, [F...])."""
    groups, cur = [], None
    for it in items:
        if isinstance(it, spec.Section):
            cur = None
            if it.title in ("Billing contact", "Technical contact (NOC)"):
                groups.append(("contact", "billing" if it.title.startswith("Billing") else "noc", it.title))
            else:
                cur = ("fields", it.title, [])
                groups.append(cur)
        elif isinstance(it, spec.Row):
            if groups and groups[-1][0] == "contact":
                continue  # contact rows are drawn as one 3-column table
            if cur is None:
                cur = ("fields", "", [])
                groups.append(cur)
            cur[2].extend(it.fields)
    return groups


def build(path, key, title, items, us):
    doc = Document()
    sec = doc.sections[0]
    sec.page_width, sec.page_height = Cm(21), Cm(29.7)
    sec.left_margin = sec.right_margin = Cm(2)
    sec.top_margin = sec.bottom_margin = Cm(1.6)
    style = doc.styles["Normal"]
    style.font.name, style.font.size = "Calibri", Pt(10)

    p = doc.add_paragraph()
    r = p.add_run(title)
    r.bold, r.font.size, r.font.color.rgb = True, Pt(18), ACCENT
    p.paragraph_format.space_after = Pt(2)
    p = doc.add_paragraph()
    r = p.add_run(f"{us.get('company') or ''}: what we need to set up your bind. Please type your details into "
                  "the empty boxes and email this document back.")
    r.font.size, r.font.color.rgb = Pt(9.5), MUTED

    heading(doc, "Our details")
    t = table(doc, 2, (5, 12))
    pairs = [x for x in spec.our_details(key, us)[1].pairs if x[0]]
    for label, value in pairs:
        row = t.add_row().cells
        write(row[0], label, color=MUTED)
        write(row[1], value, bold=True)
        shade(row[0], LABEL_BG)

    heading(doc, "Your details")
    for kind, a, b in fields_of(items):
        if kind == "contact":
            heading(doc, b, 10.5)
            t = table(doc, 3, (5, 6.5, 5.5))
            head = t.add_row().cells
            for c, label in zip(head, CONTACT_COLS):
                write(c, label, color=MUTED)
                shade(c, LABEL_BG)
            blank = t.add_row()
            blank.height = Cm(0.8)
            for c in blank.cells:
                write(c, "")
        else:
            if a:
                heading(doc, a, 10.5)
            t = table(doc, 2, (5, 12))
            for f in b:
                tr = t.add_row()
                tr.height = Cm(1.6 if f.kind == "long" else 0.8)
                row = tr.cells
                write(row[0], f.label + (" *" if f.required else ""), help_text=f.help)
                shade(row[0], LABEL_BG)
                write(row[1], f.default if f.kind != "choice" else (f.default or ""))
                if f.kind == "choice":
                    write(row[1], "", help_text="Options: " + ", ".join(f.options))
    doc.save(path)


def read_docx(path):
    """A returned Word form -> {field key: value}, the same keys the PDF form uses."""
    key = None
    doc = Document(str(path))
    text = " ".join(p.text for p in doc.paragraphs[:2])
    for k, (title, items) in spec.FORMS.items():
        if title in text:
            key, form_items = k, items
    if not key:
        return {}
    by_label = {}
    for kind, a, b in fields_of(form_items):
        if kind == "fields":
            for f in b:
                by_label[f.label] = f.key
    out, contacts = {}, iter(["billing", "noc"])
    for t in doc.tables[1:]:
        rows = [[c.text.strip() for c in r.cells] for r in t.rows]
        if rows and tuple(x.split("\n")[0] for x in rows[0]) == CONTACT_COLS:
            prefix = next(contacts, None)
            vals = rows[1] if len(rows) > 1 else ["", "", ""]
            for k, v in zip(("name", "email", "phone"), vals):
                out[f"{prefix}_{k}"] = v
            continue
        for r in rows:
            label = r[0].split("\n")[0].rstrip(" *")
            if label in by_label:
                v = r[1].split("\n")[0].strip() if len(r) > 1 else ""
                out[by_label[label]] = "" if v.startswith("Options:") else v
    return out


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("out", type=pathlib.Path)
    p.add_argument("--company", default="")
    p.add_argument("--billing", default="")
    p.add_argument("--noc", default="")
    a = p.parse_args(argv)
    return build_all(a.out, a.company, tuple(a.billing.split("|")), tuple(a.noc.split("|")))


def build_all(out, company="", billing=(), noc=()):
    out.mkdir(parents=True, exist_ok=True)
    us = {"company": company, "billing": billing, "noc": noc}
    paths = []
    for key, (title, items) in spec.FORMS.items():
        paths.append(out / f"{key}-interconnect-form.docx")
        build(paths[-1], key, title, items, us)
    return paths


if __name__ == "__main__":
    print(*main(), sep="\n")
