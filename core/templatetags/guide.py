"""Help on every page: {% page_help %}, {% tip "margin" %}, {% empty_row 7 "suppliers" %}, {% setup_checklist %}."""
from django import template
from django.utils.html import format_html

from core import help as h

register = template.Library()


@register.inclusion_tag("partials/page_help.html", takes_context=True)
def page_help(context, key=None):
    key = key or context.get("nav")
    p = h.page(key, context.get("is_client_user"))
    if p and not context.get("can_money", True):
        # Team members without Money don't see money figures, so don't explain them either.
        p = {**p, "key": [(k, v) for k, v in p.get("key", []) if k not in MONEY_TERMS]}
    return {"key": key, "p": p}


MONEY_TERMS = {"Due in", "Due out", "Margin", "Earned", "Rate in", "Rate out", "Balance", "Credit limit",
               "Sell rate", "Buy rate", "Price", "Charged"}


@register.simple_tag
def tip(key_or_text):
    """A small (i) that explains a word. Pass a glossary key or plain text."""
    text = h.GLOSSARY.get(key_or_text, key_or_text)
    return format_html('<span class="tip" tabindex="0" role="img" aria-label="{}" data-tip="{}">i</span>', text, text)


@register.inclusion_tag("partials/empty_row.html", takes_context=True)
def empty_row(context, cols, key, title=None, text=None):
    t, x, cta, url = h.EMPTY.get(key, ("Nothing here yet", "", "", ""))
    if context.get("is_client_user"):
        cta = url = ""
    return {"cols": cols, "title": title or t, "text": text if text is not None else x, "cta": cta, "url": url}


@register.inclusion_tag("partials/setup_checklist.html")
def setup_checklist():
    tracks = h.setup_steps()
    for t in tracks:
        t["done"] = sum(1 for s in t["steps"] if s[1])
        t["total"] = len(t["steps"])
        t["next"] = next((s for s in t["steps"] if not s[1]), None)
    return {"tracks": tracks, "all_done": all(t["done"] == t["total"] for t in tracks)}


@register.simple_tag
def help_js_version():
    return h.ui_payload()[1]


@register.filter
def ton(code):
    """SMPP number type code -> its name, e.g. 1 -> "International (1)"."""
    return f"{h.TON[code]} ({code})" if code in h.TON else ("" if code is None else code)


@register.filter
def npi(code):
    return f"{h.NPI[code]} ({code})" if code in h.NPI else ("" if code is None else code)


@register.simple_tag
def hangup_pill(code, tone="free"):
    """A call's end reason in words, with the raw code in its tip."""
    name, meaning = h.HANGUP.get(code, (code.replace("_", " ").capitalize(), "Code reported by the network."))
    return format_html('<span class="pill {}" data-tip="{}">{}</span>', tone, f"{meaning} Code: {code}", name)
