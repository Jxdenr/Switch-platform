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

ACCENT, MUTED, INK = RGBColor(0x1F, 0x4E, 0x79), RGBColor(0x5B, 0x66, 0x75), RGBColor(0x16, 0x20, 0x2C)
NAVY, NOTE_BG, BOX_BG, LINE = "1F4E79", "EEF3F8", "FBFCFE", "B8C2CF"
PAGE_W = 17.0  # cm between margins


def shade(cell, fill):
    pr = cell._tc.get_or_add_tcPr()
    s = OxmlElement("w:shd")
    s.set(qn("w:val"), "clear")
    s.set(qn("w:color"), "auto")
    s.set(qn("w:fill"), fill)
    pr.append(s)


def borders(cell, color=None, size=6):
    """color None = no borders."""
    pr = cell._tc.get_or_add_tcPr()
    b = OxmlElement("w:tcBorders")
    for side in ("top", "left", "bottom", "right"):
        e = OxmlElement(f"w:{side}")
        e.set(qn("w:val"), "single" if color else "nil")
        if color:
            e.set(qn("w:sz"), str(size))
            e.set(qn("w:color"), color)
        b.append(e)
    pr.append(b)


def para(cell_or_doc, text="", bold=False, size=10, color=INK, after=0, before=0, first=True):
    p = cell_or_doc.paragraphs[0] if first and hasattr(cell_or_doc, "_tc") else cell_or_doc.add_paragraph()
    p.paragraph_format.space_after, p.paragraph_format.space_before = Pt(after), Pt(before)
    if text:
        r = p.add_run(text)
        r.bold, r.font.size, r.font.color.rgb = bold, Pt(size), color
    return p


def grid(doc, widths):
    t = doc.add_table(rows=0, cols=len(widths))
    t.alignment = WD_TABLE_ALIGNMENT.CENTER
    t.autofit = False
    for i, w in enumerate(widths):
        t.columns[i].width = Cm(w)
    return t


def set_widths(row, widths):
    for c, w in zip(row.cells, widths):
        c.width = Cm(w)


def heading(doc, text, small=False):
    p = para(doc, text, bold=True, size=10.5 if small else 13, color=ACCENT,
             before=8 if small else 12, after=3)
    p.paragraph_format.keep_with_next = True
    if not small:  # a thin rule under big headings, like the PDF
        pPr = p._p.get_or_add_pPr()
        bdr = OxmlElement("w:pBdr")
        bot = OxmlElement("w:bottom")
        for k, v in (("w:val", "single"), ("w:sz", "6"), ("w:space", "1"), ("w:color", NAVY)):
            bot.set(qn(k), v)
        bdr.append(bot)
        pPr.append(bdr)


def banner(doc, title, company):
    t = grid(doc, [PAGE_W])
    c = t.add_row().cells[0]
    shade(c, NAVY)
    borders(c, None)
    para(c, title, bold=True, size=20, color=RGBColor(0xFF, 0xFF, 0xFF), before=6, after=2)
    para(c, (f"{company}: " if company else "") + "what we need to set up your bind. Takes 2 minutes.",
         size=10, color=RGBColor(0xFF, 0xFF, 0xFF), first=False)
    para(c, "Type into the boxes under Your details, save, and email this document back.",
         size=10, color=RGBColor(0xFF, 0xFF, 0xFF), after=8, first=False)


def ours(doc, pairs):
    """Shaded box, two columns of 'Label: value' lines, like the PDF."""
    half = PAGE_W / 2
    t = grid(doc, [half, half])
    for i in range(0, len(pairs), 2):
        if not any(label for label, _ in pairs[i:i + 2]):
            continue
        row = t.add_row()
        set_widths(row, [half, half])
        for c, pair in zip(row.cells, pairs[i:i + 2] + [("", "")]):
            shade(c, NOTE_BG)
            borders(c, None)
            p = para(c, before=2, after=2)
            if pair[0]:
                r = p.add_run(pair[0] + ":  ")
                r.font.size, r.font.color.rgb = Pt(9.5), MUTED
                r = p.add_run(pair[1])
                r.bold, r.font.size, r.font.color.rgb = True, Pt(10), INK


def field_row(doc, fields):
    """Labels and help above, then light boxes to type in, side by side."""
    gap = 0.3
    usable = PAGE_W - gap * (len(fields) - 1)
    total = sum(f.width for f in fields)
    widths = []
    for i, f in enumerate(fields):
        widths.append(usable * f.width / total)
        if i < len(fields) - 1:
            widths.append(gap)
    t = grid(doc, widths)
    labels, boxes = t.add_row(), t.add_row()
    set_widths(labels, widths)
    set_widths(boxes, widths)
    boxes.height = Cm(1.5 if any(f.kind == "long" for f in fields) else 0.75)
    for i, c in enumerate(labels.cells):
        borders(c, None)
        borders(boxes.cells[i], None)
        if i % 2:
            continue
        f = fields[i // 2]
        if f.key.startswith("_"):  # spacer
            continue
        para(c, f.label + (" *" if f.required else ""), bold=True, size=9.5, before=4)
        if f.help:
            para(c, f.help, size=8, color=MUTED, first=False)
        box = boxes.cells[i]
        borders(box, LINE)
        shade(box, BOX_BG)
        para(box, f.default, size=10, before=2)
        if f.kind == "choice":
            para(box, "Options: " + ", ".join(f.options), size=7.5, color=MUTED, first=False)


def build(path, key, title, items, us):
    doc = Document()
    sec = doc.sections[0]
    sec.page_width, sec.page_height = Cm(21), Cm(29.7)
    sec.left_margin = sec.right_margin = Cm(2)
    sec.top_margin, sec.bottom_margin = Cm(1.2), Cm(1.2)
    style = doc.styles["Normal"]
    style.font.name, style.font.size = "Arial", Pt(10)
    style.paragraph_format.space_after = Pt(0)

    banner(doc, title, us.get("company"))
    heading(doc, "Our details")
    ours(doc, spec.our_details(key, us)[1].pairs)
    heading(doc, "Your details")
    for it in items:
        if isinstance(it, spec.Section):
            heading(doc, it.title, small=it.small)
        elif isinstance(it, spec.Row):
            field_row(doc, it.fields)
    doc.save(path)


def read_docx(path):
    """A returned Word form -> {field key: value}, the same keys the PDF form uses.
    Tables after the banner and Our details box are the field rows, in the spec's order."""
    doc = Document(str(path))
    title = doc.tables[0].rows[0].cells[0].text if doc.tables else ""
    form = next(((k, items) for k, (t, items) in spec.FORMS.items() if title.startswith(t)), None)
    if not form:
        return {}
    rows = [it for it in form[1] if isinstance(it, spec.Row)]
    out = {}
    for row, t in zip(rows, doc.tables[2:]):
        if len(t.rows) < 2:
            continue
        cells = t.rows[1].cells
        for i, f in enumerate(row.fields):
            if 2 * i < len(cells):
                v = cells[2 * i].text.split("\n")[0].strip()
                out[f.key] = "" if v.startswith("Options:") else v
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
