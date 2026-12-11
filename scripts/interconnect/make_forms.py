"""Build the supplier and client interconnect forms as fillable PDFs.

    python3 scripts/interconnect/make_forms.py OUT_DIR [--company "Our Company Ltd"]

Fillable PDF because the other side can complete it in anything they already have (Adobe Reader,
Mac Preview, Chrome, Edge) with no account, and the answers come back as named form fields that
to_import.py reads straight into the batch import workbook.
"""
import argparse
import datetime
import pathlib
import sys

from reportlab.lib.colors import HexColor, white
from reportlab.lib.pagesizes import A4
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfgen import canvas

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import spec  # noqa: E402

W, H = A4
M = 40                        # page margin
INK, MUTED, LINE = HexColor("#16202c"), HexColor("#5b6675"), HexColor("#b8c2cf")
ACCENT, NOTE_BG, BOX_BG = HexColor("#1f4e79"), HexColor("#eef3f8"), HexColor("#fbfcfe")
GAP = 10                      # space between fields in a row
BOX = 18                      # height of a one-line box
LONG = 34                     # height of a multi-line box
VERSION = "Form version " + datetime.date.today().strftime("%Y-%m")


def wrap(text, font, size, width):
    lines, line = [], ""
    for word in text.split():
        trial = f"{line} {word}".strip()
        if stringWidth(trial, font, size) <= width:
            line = trial
        else:
            lines.append(line)
            line = word
    if line:
        lines.append(line)
    return lines


class Builder:
    def ours(self, o):
        """Our side as plain "Label: value" lines, two columns, filled row by row."""
        rows = (len(o.pairs) + 1) // 2
        h = rows * 16 + 16
        self.need(h)
        c = self.c
        c.setFillColor(NOTE_BG)
        c.roundRect(M, self.y - h, W - 2 * M, h, 4, stroke=0, fill=1)
        colw = (W - 2 * M - 24) / 2
        for i, (label, value) in enumerate(o.pairs):
            if not label:
                continue
            x = M + 12 + (i % 2) * (colw + 12)
            y = self.y - 18 - (i // 2) * 16
            c.setFillColor(MUTED)
            c.setFont("Helvetica", 9)
            c.drawString(x, y, label + ":")
            c.setFillColor(INK)
            c.setFont("Helvetica-Bold", 9.5)
            c.drawString(x + stringWidth(label + ": ", "Helvetica", 9) + 2, y, value)
        self.y -= h + 6

    def __init__(self, path, title, company):
        self.c = canvas.Canvas(str(path), pagesize=A4)
        self.c.setTitle(title)
        self.c.setAuthor(company or "")
        self.title, self.company, self.page = title, company, 0
        self.new_page()

    # ---------- page furniture ----------
    def new_page(self):
        if self.page:
            self.c.showPage()
        self.page += 1
        c = self.c
        if self.page == 1:
            c.setFillColor(ACCENT)
            c.rect(0, H - 92, W, 92, stroke=0, fill=1)
            c.setFillColor(white)
            c.setFont("Helvetica-Bold", 20)
            c.drawString(M, H - 46, self.title)
            c.setFont("Helvetica", 10)
            who = f"{self.company}: " if self.company else ""
            c.drawString(M, H - 66, who + "what we need to set up your bind. Takes 2 minutes.")
            c.drawString(M, H - 80, "Fill it in on screen, save it and email it back.")
            self.y = H - 112
        else:
            c.setFillColor(MUTED)
            c.setFont("Helvetica", 8)
            c.drawString(M, H - 26, self.title + (f" - {self.company}" if self.company else ""))
            self.y = H - 44
        c.setFillColor(MUTED)
        c.setFont("Helvetica", 8)
        c.drawString(M, 22, VERSION)
        c.drawRightString(W - M, 22, f"Page {self.page}")

    def need(self, h):
        if self.y - h < 40:
            self.new_page()

    # ---------- blocks ----------
    def section(self, s):
        if s.small:
            self.need(70)
            self.y -= 6
            self.c.setFillColor(ACCENT)
            self.c.setFont("Helvetica-Bold", 10)
            self.c.drawString(M, self.y - 10, s.title)
            self.y -= 18
            return
        intro = wrap(s.intro, "Helvetica", 9, W - 2 * M) if s.intro else []
        self.need(34 + 12 * len(intro) + 60)   # keep a heading with its first field
        self.y -= 14
        c = self.c
        c.setFillColor(ACCENT)
        c.setFont("Helvetica-Bold", 13)
        c.drawString(M, self.y - 12, s.title)
        c.setStrokeColor(ACCENT)
        c.setLineWidth(1)
        c.line(M, self.y - 17, W - M, self.y - 17)
        self.y -= 30
        c.setFillColor(MUTED)
        c.setFont("Helvetica", 9)
        for line in intro:
            c.drawString(M, self.y - 9, line)
            self.y -= 12
        self.y -= 4

    def note(self, text, title=""):
        lines = wrap(text, "Helvetica", 8.5, W - 2 * M - 20)
        h = 12 * len(lines) + (14 if title else 0) + 12
        self.need(h + 6)
        c = self.c
        c.setFillColor(NOTE_BG)
        c.setStrokeColor(NOTE_BG)
        c.roundRect(M, self.y - h, W - 2 * M, h, 4, stroke=0, fill=1)
        c.setFillColor(ACCENT)
        c.rect(M, self.y - h, 3, h, stroke=0, fill=1)
        ty = self.y - 14
        if title:
            c.setFillColor(INK)
            c.setFont("Helvetica-Bold", 9)
            c.drawString(M + 12, ty, title)
            ty -= 14
        c.setFillColor(INK)
        c.setFont("Helvetica", 8.5)
        for line in lines:
            c.drawString(M + 12, ty, line)
            ty -= 12
        self.y -= h + 8

    def widget(self, f, name, x, y, w, h, tooltip):
        form, c = self.c.acroForm, self.c
        common = dict(name=name, tooltip=tooltip[:250], x=x, y=y, width=w, height=h, borderColor=LINE,
                      fillColor=BOX_BG, textColor=INK, borderWidth=0.8, forceBorder=True)
        if f.kind == "choice":
            value = f.default if f.default in f.options else (f.options[0] if f.options else "")
            form.choice(value=value, options=f.options, fontName="Helvetica", fontSize=8.5,
                        fieldFlags="combo edit", **common)
        elif f.kind == "long":
            form.textfield(value=f.default, fontName="Helvetica", fontSize=9, fieldFlags="multiline", **common)
        else:
            form.textfield(value=f.default, fontName="Helvetica", fontSize=9, maxlen=0, **common)
        c.setStrokeColor(LINE)

    def field_height(self, f, w):
        if f.kind == "check":
            return 12 * len(wrap(f.label, "Helvetica", 9.5, w - 24)) + 6
        help_lines = wrap(f.help, "Helvetica", 7.5, w) if f.help else []
        return 13 + 9.5 * len(help_lines) + 2 + (LONG if f.kind == "long" else BOX) + 8

    def row(self, r):
        usable = W - 2 * M - GAP * (len(r.fields) - 1)
        widths = [usable * f.width / sum(x.width for x in r.fields) for f in r.fields]
        h = max(self.field_height(f, w) for f, w in zip(r.fields, widths))
        self.need(h)
        x = M
        c = self.c
        for f, w in zip(r.fields, widths):
            top = self.y
            if f.key.startswith("_"):  # spacer
                x += w + GAP
                continue
            if f.kind == "check":
                self.c.acroForm.checkbox(name=f.key, tooltip=f.label[:250], x=x, y=top - 14, size=13,
                                         buttonStyle="check", borderColor=ACCENT, fillColor=white,
                                         textColor=ACCENT, borderWidth=1, forceBorder=True)
                c.setFillColor(INK)
                c.setFont("Helvetica", 9.5)
                ly = top - 11
                for line in wrap(f.label, "Helvetica", 9.5, w - 24):
                    c.drawString(x + 22, ly, line)
                    ly -= 12
            else:
                c.setFillColor(INK)
                c.setFont("Helvetica-Bold", 9)
                c.drawString(x, top - 10, f.label + (" *" if f.required else ""))
                ly = top - 21
                c.setFillColor(MUTED)
                c.setFont("Helvetica", 7.5)
                for line in wrap(f.help, "Helvetica", 7.5, w) if f.help else []:
                    c.drawString(x, ly, line)
                    ly -= 9.5
                bh = LONG if f.kind == "long" else BOX
                # Boxes in one row line up along the bottom, whatever the help length above them.
                self.widget(f, f.key, x, self.y - h + 8, w, bh, f"{f.label}. {f.help}")
            x += w + GAP
        self.y -= h

    def table(self, t):
        usable = W - 2 * M - 6 * (len(t.cols) - 1)
        widths = [usable * f.width / sum(x.width for x in t.cols) for f in t.cols]
        help_h = max(len(wrap(f.help, "Helvetica", 7.5, w)) for f, w in zip(t.cols, widths)) * 9.5
        self.need(16 + help_h + (BOX + 4) * 2)
        c, x = self.c, M
        for f, w in zip(t.cols, widths):
            c.setFillColor(INK)
            c.setFont("Helvetica-Bold", 9)
            c.drawString(x, self.y - 10, f.label)
            c.setFillColor(MUTED)
            c.setFont("Helvetica", 7.5)
            ly = self.y - 21
            for line in wrap(f.help, "Helvetica", 7.5, w):
                c.drawString(x, ly, line)
                ly -= 9.5
            x += w + 6
        self.y -= 16 + help_h
        for n in range(1, t.rows + 1):
            self.need(BOX + 4)
            x = M
            for f, w in zip(t.cols, widths):
                self.widget(f, f"{t.prefix}{n}_{f.key}", x, self.y - BOX, w, BOX, f"Line {n}: {f.label}. {f.help}")
                x += w + 6
            self.y -= BOX + 4
        self.y -= 6
        if t.help:
            self.note(t.help)

    def build(self, items):
        for it in items:
            if isinstance(it, spec.Section):
                self.section(it)
            elif isinstance(it, spec.Ours):
                self.ours(it)
            elif isinstance(it, spec.Note):
                self.note(it.text, it.title)
            elif isinstance(it, spec.Row):
                self.row(it)
            elif isinstance(it, spec.Table):
                self.table(it)
        self.c.save()


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("out", type=pathlib.Path)
    p.add_argument("--company", default="", help="Our company name, shown at the top of each form.")
    p.add_argument("--billing", default="", help='Our billing contact: "Name|email|phone".')
    p.add_argument("--noc", default="", help='Our technical contact: "Name|email|phone".')
    a = p.parse_args(argv)
    return build_all(a.out, a.company, tuple(a.billing.split("|")), tuple(a.noc.split("|")))


def build_all(out, company="", billing=(), noc=()):
    out.mkdir(parents=True, exist_ok=True)
    paths = []
    for key, (title, items) in spec.FORMS.items():
        paths.append(out / f"{key}-interconnect-form.pdf")
        us = {"company": company, "billing": billing, "noc": noc}
        Builder(paths[-1], title, company).build(spec.our_details(key, us) + items)
    return paths


if __name__ == "__main__":
    print(*main(), sep="\n")
