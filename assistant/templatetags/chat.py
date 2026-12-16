import re

from django import template
from django.utils.html import escape
from django.utils.safestring import mark_safe

register = template.Library()

# Portal pages the AI links to, written as plain paths ("/binds/"). Only these become links.
_PATH = re.compile(r"(?<![\w/:.])(/(?:help|binds|sms|wholesale|numbers|statements|accounts|billing-groups|voice|"
                   r"captures|settings)/[\w\-/?=&;.]*?)(?=[.,;:)]?(?:\s|$))")


_BOLD = re.compile(r"\*\*(?=\S)([^*\n]{1,200}?)(?<=\S)\*\*")


@register.filter
def chat_text(text):
    """Escape a chat message, keep its line breaks, turn portal paths into links and **this** into bold."""
    html = escape(text or "")
    html = _BOLD.sub(r"<b>\1</b>", html)
    html = _PATH.sub(lambda m: f'<a href="{m.group(1)}">{m.group(1)}</a>', html)
    return mark_safe(html.replace("\n", "<br>"))
