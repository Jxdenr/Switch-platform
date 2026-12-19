import re

from django import template
from django.utils.html import escape
from django.utils.safestring import mark_safe

register = template.Library()

# Portal pages the AI links to, written as plain paths ("/binds/"). Only these become links.
_PATH = re.compile(r"(?<![\w/:.])(/(?:help|binds|sms|wholesale|numbers|statements|accounts|billing-groups|voice|"
                   r"captures|settings)/[\w\-/?=&;.]*?)(?=[.,;:)]?(?:\s|$))")


_BOLD = re.compile(r"\*\*(?=\S)([^*\n]{1,200}?)(?<=\S)\*\*")
_CODE = re.compile(r"`([^`\n]{1,120})`")
_BULLET = re.compile(r"^\s*(?:[-*•])\s+(.*)$")
_NUMBERED = re.compile(r"^\s*(\d{1,3})[.)]\s+(.*)$")
_HEADING = re.compile(r"^\s*#{1,6}\s+(.*)$")


def _inline(line):
    line = _CODE.sub(r"<code>\1</code>", line)
    line = _BOLD.sub(r"<b>\1</b>", line)
    return _PATH.sub(lambda m: f'<a href="{m.group(1)}">{m.group(1)}</a>', line)


@register.filter
def chat_text(text):
    """Escape a chat message and format it for the chat bubbles: line breaks, **bold**, `codes`, "- " bullet
    lists, "1. " numbered lists and "## " headings (shown as a bold line). Portal paths become links.
    Everything is escaped first, so only these few tags can come out of it."""
    lines = escape(text or "").split("\n")
    out, kind, chunk = [], None, []   # kind: "ul" / "ol" while a list is open, else None

    def flush():
        nonlocal kind, chunk
        if kind:
            out.append(f"<{kind}>" + "".join(f"<li>{_inline(i)}</li>" for i in chunk) + f"</{kind}>")
        elif chunk:
            out.append("<br>".join(_inline(i) for i in chunk))
        kind, chunk = None, []

    blank = False
    for line in lines:
        b, n, h = _BULLET.match(line), _NUMBERED.match(line), _HEADING.match(line)
        if not line.strip():
            flush()
            blank = True
            continue
        want = "ul" if b else "ol" if n else None
        if want != kind or h or (blank and out):
            flush()
            if blank and out and not want:
                out.append('<span class="gap"></span>')
        blank = False
        if h:
            out.append(f'<b class="h">{_inline(h.group(1))}</b>')
            continue
        kind = want
        chunk.append(b.group(1) if b else n.group(2) if n else line)
    flush()
    return mark_safe("".join(out))
