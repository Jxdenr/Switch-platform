"""What changed, in words: before and after values for the activity log.

Every save through a form records which fields changed and from what to what, so an owner can
answer "who changed this rate, and what was it before?" weeks later (billing disputes, a bind that
suddenly stopped working). Secrets are never written down: only that they changed.
"""
from decimal import Decimal

from django import forms

SECRET_WORDS = ("password", "secret", "api_key", "token", "pin")
MAX_TEXT = 120


def is_secret(name):
    n = name.lower()
    return n == "key" or any(w in n for w in SECRET_WORDS)


def plain(field, value):
    """A value as a person reads it: names not ids, Yes/No not True/False, dropdown words not codes."""
    if value is None or value == "" or value == [] or (hasattr(value, "exists") and not value.exists()):
        return "(empty)"
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if isinstance(field, forms.ModelMultipleChoiceField) or hasattr(value, "model"):
        items = list(value.all() if hasattr(value, "all") else value)
        if field is not None and items and not hasattr(items[0], "pk"):
            items = list(field.queryset.filter(pk__in=items))
        return ", ".join(sorted(str(x) for x in items)) or "(empty)"
    if isinstance(field, forms.ModelChoiceField):
        if not hasattr(value, "pk"):
            obj = field.queryset.filter(pk=value).first()
            return str(obj) if obj else "(removed)"
        return str(value)
    if isinstance(field, forms.ChoiceField) and getattr(field, "choices", None):
        words = {str(k): v for k, v in field.choices if not isinstance(v, (list, tuple))}
        if isinstance(value, (list, tuple)):
            return ", ".join(str(words.get(str(v), v)) for v in value) or "(empty)"
        if str(value) in words:
            return str(words[str(value)])
    if isinstance(value, Decimal):
        return format(value.normalize(), "f")
    text = str(value)
    return text if len(text) <= MAX_TEXT else text[:MAX_TEXT - 1] + "…"


def form_changes(form, prefix=""):
    """{label: [before, after]} for each field this bound, valid form changed."""
    out = {}
    if not form.is_bound or not hasattr(form, "cleaned_data"):
        return out
    for name in form.changed_data:
        field = form.fields.get(name)
        if field is None or name not in form.cleaned_data:
            continue
        label = prefix + str(field.label or name.replace("_", " ").capitalize())
        if is_secret(name):
            out[label] = ["(hidden)", "(changed)"]
            continue
        before = form.initial.get(name, field.initial)
        if callable(before):
            before = before()
        b, a = plain(field, before), plain(field, form.cleaned_data[name])
        if b != a:
            out[label] = [b, a]
    return out


def formset_changes(formset, describe=lambda f, i: f"Row {i}"):
    """Changes in an inline formset (e.g. a billing group's rate rows): added, changed and removed rows."""
    out = {}
    for i, f in enumerate(formset.forms, 1):
        if not getattr(f, "cleaned_data", None):
            continue
        name = describe(f, i)
        if f.cleaned_data.get("DELETE"):
            if f.instance.pk:
                out[f"{name}: removed"] = ["row", "(removed)"]
            continue
        if not f.instance.pk or not f.initial:
            if f.has_changed():
                out[f"{name}: added"] = ["(none)", ", ".join(
                    f"{f.fields[n].label or n}: {plain(f.fields[n], f.cleaned_data.get(n))}"
                    for n in f.changed_data if n in f.fields and n != "DELETE" and not is_secret(n))]
            continue
        out.update(form_changes(f, prefix=f"{name}, "))
    return out


def instance_values(obj, fields):
    """Snapshot of a record's fields before a change made without a form (e.g. a deleted row)."""
    return {f: plain(None, getattr(obj, f, None)) if not is_secret(f) else "(hidden)" for f in fields}


# What each kind of entry means, for the Activity page. Matched on the start of the action.
AREAS = [
    ("account", "Companies"), ("smpp-user", "Connections"), ("http-user", "Connections"), ("smsc", "Connections"),
    ("client-smsc", "Connections"), ("http-endpoint", "Connections"), ("wholesale-key", "Connections"),
    ("billing_group", "Numbers and rates"), ("numbers", "Numbers and rates"),
    ("wholesale", "Outbound SMS"), ("block_rule", "Blocking rules"), ("sms", "SMS records"),
    ("document", "Statements and invoices"), ("import", "Imports"), ("capture", "Bind captures"), ("route_test", "Route tests"),
    ("login", "Sign-ins and logins"), ("password", "Sign-ins and logins"), ("username", "Sign-ins and logins"),
    ("2fa", "Sign-ins and logins"), ("terms", "Sign-ins and logins"),
    ("portal", "Portal settings"), ("alerts", "Portal settings"), ("connector", "Claude connector"),
    ("assistant", "AI help"),
]
AREA_NAMES = sorted({a for _, a in AREAS})

VERBS = {"add": "Added", "save": "Changed", "delete": "Deleted", "send": "Sent", "export": "Exported",
         "resend": "Resent", "run": "Imported", "check": "Checked an import of", "allocate": "Allocated",
         "unallocate": "Took back", "block": "Blocked", "unblock": "Unblocked", "move": "Moved",
         "topup": "Changed the balance of", "settings": "Changed settings of", "start": "Started",
         "download": "Downloaded", "create": "Created", "update": "Changed", "change": "Changed",
         "accepted": "Agreed to", "undo": "Undid", "test": "Sent a test of", "ip_refused": "Refused (IP) for"}

THINGS = {"account": "company", "smpp-user": "SMPP user", "http-user": "HTTP user", "smsc": "SMSC connection",
          "client-smsc": "client SMSC connection", "http-endpoint": "HTTP endpoint",
          "wholesale-key": "Outbound SMS HTTP key", "billing_group": "billing group", "numbers": "numbers",
          "wholesale.route": "route plan entry", "wholesale.plan": "route plan",
          "wholesale.customer": "Outbound SMS customer settings", "wholesale.vendor": "vendor settings",
          "wholesale.rates": "rates", "wholesale.topup": "balance", "wholesale.smpp_settings": "SMPP settings",
          "block_rule": "blocking rule", "document": "statement or invoice", "import": "file",
          "capture": "bind capture", "login": "login", "password": "password", "username": "username",
          "2fa": "two-step sign-in", "terms": "Terms", "portal": "portal", "alerts": "alert settings",
          "sms": "SMS records"}

FULL = {"login": "Signed in", "login.ip_refused": "Sign-in refused: IP not allowed",
        "portal.settings": "Changed portal settings", "alerts.settings": "Changed alert settings",
        "alerts.test": "Sent a test alert", "wholesale.topup": "Changed an Outbound SMS balance",
        "wholesale.smpp_settings": "Changed Outbound SMS SMPP settings", "2fa.enable": "Turned on two-step sign-in",
        "2fa.disable": "Turned off two-step sign-in", "terms.accepted": "Agreed to the Terms",
        "sms.export": "Downloaded SMS records", "import.check": "Checked an import file",
        "import.run": "Imported a file", "document.paid": "Marked an invoice or statement paid",
        "document.unpaid": "Marked an invoice or statement not paid"}


def area_of(action):
    for prefix, name in AREAS:
        if action == prefix or action.startswith(prefix + "."):
            return name
    return "Other"


def describe(action):
    """'billing_group.save' -> 'Changed billing group'. Falls back to the raw action words."""
    if action in FULL:
        return FULL[action]
    parts = action.split(".")
    verb = VERBS.get(parts[-1])
    thing = THINGS.get(".".join(parts[:2])) or THINGS.get(parts[0])
    if parts[0] == "wholesale" and parts[-1] in ("buy", "sell"):
        return f"Imported {parts[-1]} rates"
    if verb and thing:
        return f"{verb} {thing}"
    return action.replace(".", " ").replace("_", " ").capitalize()
