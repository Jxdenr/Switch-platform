"""Finds anything on a rendered page that has no plain-English explanation.

Mirrors what static/js/guide.js does in the browser: it reads the same core.help dictionaries and
normalises labels the same way (core.help.norm). Used by tests/test_explanations.py.
"""
from html.parser import HTMLParser

from core import help as h

VOID = {"input", "br", "img", "hr", "meta", "link", "source", "wbr", "area", "col", "base", "embed", "param", "track"}


class _Node:
    def __init__(self, tag, attrs, parent):
        self.tag, self.attrs, self.parent = tag, attrs, parent
        self.children, self.text = [], []

    @property
    def classes(self):
        return (self.attrs.get("class") or "").split()

    def ancestors(self):
        n = self.parent
        while n:
            yield n
            n = n.parent

    def closest(self, pred):
        return next((a for a in [self, *self.ancestors()] if pred(a)), None)

    def walk(self):
        for c in self.children:
            if isinstance(c, _Node):
                yield c
                yield from c.walk()

    def content(self, skip=lambda n: False):
        out = []
        for c in self.children:
            if isinstance(c, _Node):
                if not skip(c) and c.tag not in ("script", "style", "svg"):
                    out.append(c.content(skip))
            else:
                out.append(c)
        return " ".join("".join(out).split())


class _Tree(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = self.cur = _Node("root", {}, None)

    def handle_starttag(self, tag, attrs):
        n = _Node(tag, dict(attrs), self.cur)
        self.cur.children.append(n)
        if tag not in VOID:
            self.cur = n

    def handle_startendtag(self, tag, attrs):
        self.cur.children.append(_Node(tag, dict(attrs), self.cur))

    def handle_endtag(self, tag):
        n = self.cur
        while n is not self.root and n.tag != tag:
            n = n.parent
        if n is not self.root:
            self.cur = n.parent

    def handle_data(self, data):
        self.cur.children.append(data)


def _is_tip(n):
    return "tip" in n.classes


def missing(html, page_key, is_client=False):
    """Every unexplained thing on the page, as readable strings ("column 'Due in'", ...)."""
    t = _Tree()
    t.feed(html)
    out = []
    nodes = list(t.root.walk())

    # Column headers, figures (KPI labels) and status pills.
    for n in nodes:
        if n.tag == "th" or (n.tag == "b" and n.parent and "kpi" in n.parent.classes) or "pill" in n.classes:
            if n.tag == "th" and any(c.tag == "input" and not c.closest(lambda a: "thf-pop" in a.classes)
                                     for c in n.walk()):
                continue  # the select-all tick box: explained by its own control entry
            if n.closest(lambda a: a.attrs.get("data-tip") is not None or "tip" in a.classes) and n.tag != "th":
                continue
            label = h.norm(n.content(lambda c: _is_tip(c) or "thf-pop" in c.classes))
            if not any(ch.isalpha() for ch in label):
                continue  # a figure such as "240" or "78%": its column or card says what it is
            if label and not h.term(label, page_key, is_client):
                kind = "column" if n.tag == "th" else "pill" if "pill" in n.classes else "figure"
                out.append(f"{kind} '{label}'")

    # Every control: a visible help line in its .field, or an entry in CONTROLS. Fixed choices: every option.
    for n in nodes:
        if n.tag not in ("input", "select", "textarea"):
            continue
        typ = n.attrs.get("type", "text")
        if typ in ("hidden", "submit", "button", "reset", "image"):
            continue
        name = h.base_name(n.attrs.get("name") or n.attrs.get("id") or "")
        field = n.closest(lambda a: "field" in a.classes)
        help_line = field and any("help" in c.classes and (c.content() or c.attrs.get("id")) for c in field.walk())
        if not (help_line or h.control(name, page_key, is_client) or n.attrs.get("data-help")):
            out.append(f"control '{name}' ({n.tag})")
        if n.tag == "select" and name not in h.PICKERS:
            for o in (c for c in n.walk() if c.tag == "option"):
                v = o.attrs.get("value", o.content())
                if v and not h.option(name, v, page_key):
                    out.append(f"option '{name}={v}' ({o.content()})")
        if typ == "radio" and name not in h.PICKERS and not h.option(name, n.attrs.get("value", ""), page_key):
            out.append(f"option '{name}={n.attrs.get('value')}' (radio)")

    # Buttons and button-styled links.
    for n in nodes:
        is_btn = n.tag == "button" or (n.tag in ("a", "summary") and "btn" in n.classes)
        if not is_btn or n.attrs.get("title") or n.closest(lambda a: "pagehelp" in a.classes):
            continue
        label = h.norm_button(n.content())
        if label and not h.button(label, page_key):
            out.append(f"button '{label}'")
    return sorted(set(out))
