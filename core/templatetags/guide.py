"""Help on every page: {% page_help %}, {% tip "margin" %}, {% empty_row 7 "suppliers" %}, {% setup_checklist %}."""
from django import template
from django.utils.html import format_html
from django.utils.safestring import mark_safe

from core import help as h

register = template.Library()


@register.inclusion_tag("partials/page_help.html", takes_context=True)
def page_help(context, key=None):
    key = key or context.get("nav")
    p = h.page(key, context.get("is_client_user"))
    if p and not context.get("can_money", True):
        # Team members without Money don't see money figures, so don't explain them either.
        p = {**p, "key": [(k, v) for k, v in p.get("key", []) if k not in MONEY_TERMS]}
    if p and context.get("see"):
        p = {**p, "steps": [(t, u) for t, u in p.get("steps", []) if reachable(u, context["see"])]}
    return {"key": key, "p": p}


# Which area each page belongs to (first match wins), so help never links a login to a page it can't open.
AREAS = [("/sms/stats", ("money",)), ("/voice/stats", ("money",)), ("/sms/", ("sms",)), ("/voice/", ("voice",)),
         ("/numbers/", ("numbers",)), ("/billing-groups/", ("numbers",)), ("/wholesale/", ("wholesale",)),
         ("/suppliers/", ("customers", "money")), ("/clients/", ("customers", "money")),
         ("/accounts/new", ("customers",)), ("/accounts/", ("customers", "money")), ("/binds/", ("customers",)),
         ("/captures/", ("customers",)), ("/statements/", ("money",)), ("/billing/", ("money",))]


def reachable(url, see):
    for prefix, areas in AREAS:
        if url.startswith(prefix):
            return any(see.get(a) for a in areas)
    return True


MONEY_TERMS = {"Due in", "Due out", "Margin", "Earned", "Rate in", "Rate out", "Balance", "Credit limit",
               "Sell rate", "Buy rate", "Price", "Charged", "Money in", "Money out"}


@register.simple_tag
def tip(key_or_text):
    """A small (i) that explains a word. Pass a glossary key or plain text."""
    text = h.GLOSSARY.get(key_or_text, key_or_text)
    return format_html('<span class="tip" tabindex="0" role="img" aria-label="{}" data-tip="{}">i</span>', text, text)


@register.inclusion_tag("partials/empty_row.html", takes_context=True)
def empty_row(context, cols, key, title=None, text=None):
    t, x, cta, url = h.EMPTY.get(key, ("Nothing here yet", "", "", ""))
    if context.get("is_client_user") or (url and context.get("see") and not reachable(url, context["see"])):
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
def code(key, style="pill", prefix=""):
    """A real telecom status code, e.g. "503 Service Unavailable", with what it means on hover.
    style "pill" colours it by outcome; "text" is plain monospace for tables of codes."""
    if not key:
        return ""
    from core.codes import explain
    c = explain(key)
    label = f"{prefix}{c.label}"
    if style == "text":
        return format_html('<span class="mono codetext" tabindex="0" data-tip="{}">{}</span>', c.tip, label)
    return format_html('<span class="pill {} mono" tabindex="0" data-tip="{}">{}</span>', c.tone, c.tip, label)


@register.simple_tag
def sms_status(m):
    """An inbound SMS's status in plain words (Accepted, Rejected or Routed). Our reason and
    the real code (the Client's answer, or what we told the Supplier) are on hover and in the Status code column."""
    from core.codes import explain
    # Rejected is grey, not red: a send-back or a block rule is the switch doing what it was set up to do.
    # Red is kept for real failures: a Client's system refusing an SMS we tried to pass on.
    tone = {"routed": "ok", "rejected": "free", "accepted": "free"}[m.outcome]
    if m.outcome == "accepted" and m.status == m.FAILED:
        tone = "bad"
    reason = m.get_status_display() + (f": {m.last_error}" if m.last_error else "")
    tip = f"{m.OUTCOME_TIPS[m.outcome]} Detail: {reason}."
    if m.outcome == "rejected" and m.status != m.BLOCKED:
        tip += " This is normal, not an error: we sent it back to the Supplier as set on their account."
    if m.status_code:
        c = explain(m.status_code)
        tip += f" Code {c.label}: {c.tip}"
    return format_html('<span class="pill {}" tabindex="0" data-tip="{}">{}</span>', tone, tip, m.get_outcome_display())


@register.simple_tag
def sms_status_code(m):
    """The real code behind an inbound SMS's status, small, with its meaning on hover."""
    from core.codes import explain
    if not m.status_code:
        return format_html('<span class="muted">—</span>')
    c = explain(m.status_code)
    return format_html('<span class="mono small" tabindex="0" data-tip="{}">{}</span>', c.tip, c.label)


@register.simple_tag
def call_cause(call):
    """A call's hang-up cause (Q.850, or the switch's own) and its final SIP answer, each explained."""
    from core.codes import hangup_key
    cause = call.hangup_cause or ("NORMAL_CLEARING" if call.billsec else "")
    key = hangup_key(cause, call.hangup_cause_q850)
    parts = [code(key) if key else ""]
    if call.sip_code:
        parts.append(code(f"sip:{call.sip_code}", prefix="SIP "))
    html = " ".join(p for p in parts if p)  # each part is already escaped by format_html
    return mark_safe(f'<span class="codes">{html}</span>') if html else format_html('<span class="pill free">—</span>')


@register.filter
def can_open(url, see):
    """{% if url|can_open:see %}: whether this login may open that page (see core.context.nav)."""
    return not see or reachable(str(url), see)
