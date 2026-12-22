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
    "tests/new": {
        "action": r"/tests/new/[^/]+/[^/]+/?(?:\?.*)?$",
        "template": "routetests/new.html",
    },
    "wholesale top-up": {
        "action": r"/wholesale/accounts/[^/]+/?(?:\?.*)?$",
        "template": "wholesale/account.html", "field": ("action", "topup"),
    },
    "import check": {"action": r"/import/[^/]+/?(?:\?.*)?$", "template": "imports/check.html"},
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
    if "field" in spec and spec["field"] not in form["fields"]:
        return False
    explicit = bool(action and "action" in spec and re.search(spec["action"], action))
    self_post = not action and page == spec.get("template")
    return explicit or self_post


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

    def test_explicit_actions_are_scanned_on_other_pages(self):
        cases = [
            ("tests/new", "/tests/new/sms/1/", ""),
            ("import check", "/import/1/", ""),
            ("wholesale top-up", "/wholesale/accounts/1/", '<input name="action" value="topup">'),
        ]
        for endpoint, action, fields in cases:
            with self.subTest(endpoint=endpoint):
                parser = FormScanner()
                parser.feed(f'<form method="post" action="{action}">{fields}</form>')
                parser.close()
                form = parser.forms[0]
                self.assertTrue(matches_endpoint(ENDPOINTS[endpoint], "other.html", form))
                self.assertNotIn("data-once", form["attrs"])

    def test_wholesale_settings_are_not_topups(self):
        parser = FormScanner()
        parser.feed('<form method="post" action="/wholesale/accounts/1/">'
                    '<input name="action" value="customer"></form>')
        parser.close()
        self.assertFalse(matches_endpoint(ENDPOINTS["wholesale top-up"], "other.html", parser.forms[0]))
