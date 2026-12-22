"""Check the pages with side effects retain their submit feedback hooks."""
import re
from pathlib import Path

from django.test import SimpleTestCase

ROOT = Path(__file__).resolve().parents[1]


class OnceFormPages(SimpleTestCase):
    def test_side_effect_forms_have_feedback(self):
        cases = [
            ("crm/account_detail.html", "/documents/send/", "Sending…"),
            ("routetests/new.html", "Place test call", "Sending…"),
            ("wholesale/account.html", 'value="topup"', None),
            ("imports/check.html", 'value="import"', None),
            ("sms/records.html", "/resend/", "Sending…"),
        ]
        for page, marker, label in cases:
            with self.subTest(page=page):
                source = (ROOT / "templates" / page).read_text(encoding="utf-8")
                forms = re.findall(r"<form\\b.*?</form>", source, re.DOTALL)
                matches = [form for form in forms if marker in form]
                self.assertTrue(matches)
                for form in matches:
                    self.assertRegex(form, r"<form\\b[^>]*\\bdata-once(?:\\s|>)")
                    if label:
                        self.assertIn('data-once-label="' + label + '"', form)
                    if page == "imports/check.html":
                        self.assertRegex(form, r"<button\\b[^>]*data-once-submit[^>]*>")

    def test_base_loads_shared_script(self):
        base = (ROOT / "templates/base.html").read_text(encoding="utf-8")
        self.assertIn("js/once.js", base)
        self.assertTrue((ROOT / "static/js/once.js").is_file())
