"""Scan templates for side-effect forms that need submit feedback."""
import re
from html.parser import HTMLParser
from pathlib import Path

from django.test import SimpleTestCase

TEMPLATES = Path(__file__).resolve().parents[1] / "templates"

# AGENTS.md, “One click = one action” (PR 334). Match explicit action URLs
# across all templates, and self-posts by template and optional action field.
ENDPOINTS = {
    "documents/send": {"action": r"/documents/send/?(?:\?.*)?$"},
    "tests/new": {"template": "routetests/new.html"},
    "wholesale top-up": {
        "template": "wholesale/account.html", "field": ("action", "topup"),
    },
    "import check": {"template": "imports/check.html"},
    "sms resend": {"action": r"/sms/[^/]+/resend/?(?:\?.*)?$"},
}


class FormScanner(HTMLParser):
    def __init__(self):
        super().__init__()
        self.forms = []
        self.current = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "form":
            self.current = {"attrs": attrs, "line": self.getpos()[0], "fields": set()}
            self.forms.append(self.current)
        elif self.current is not None and tag == "input":
            self.current["fields"].add((attrs.get("name"), attrs.get("value")))

    def handle_endtag(self, tag):
        if tag == "form":
            self.current = None


def matches_endpoint(spec, page, form):
    attrs = form["attrs"]
    action = attrs.get("action") or ""
    if "action" in spec:
        return bool(re.search(spec["action"], action))
    return (
        not action
        and page == spec["template"]
        and ("field" not in spec or spec["field"] in form["fields"])
    )


class OnceFormScan(SimpleTestCase):
    def test_side_effect_posts_have_once_attribute(self):
        seen = set()
        missing = []
        for path in sorted(TEMPLATES.rglob("*.html")):
            page = path.relative_to(TEMPLATES).as_posix()
            parser = FormScanner()
            parser.feed(path.read_text(encoding="utf-8"))
            parser.close()
            for form in parser.forms:
                attrs = form["attrs"]
                if (attrs.get("method") or "get").lower() != "post":
                    continue
                for endpoint, spec in ENDPOINTS.items():
                    if matches_endpoint(spec, page, form):
                        seen.add(endpoint)
                        if "data-once" not in attrs:
                            missing.append(
                                f"{page}:{form['line']} POST "
                                f"{attrs.get('action') or '(self)'} ({endpoint})"
                            )
        self.assertFalse(missing, "Missing data-once:\n" + "\n".join(missing))
        self.assertEqual(set(ENDPOINTS) - seen, set(), "Side-effect forms no longer found")
