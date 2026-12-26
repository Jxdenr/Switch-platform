"""Rate card PDF treats account and note text as text, not ReportLab markup."""
from types import SimpleNamespace
from unittest.mock import patch

from django.test import SimpleTestCase
from reportlab.platypus import Paragraph

from inventory import ratecards


class RateCardPdfMarkupTests(SimpleTestCase):
    def test_user_text_is_literal_and_does_not_open_images(self):
        card = SimpleNamespace(
            account='A&B <img src="/synthetic/missing.png"/>',
            note='Prices <b>valid https://example.invalid/ <img src="https://example.invalid/a.png"/>',
            effective_from=None,
            version=1,
            channel=ratecards.SMS,
            currency="GBP",
        )
        company = "Example & Co"
        with patch.object(ratecards, "export_rows", return_value=[]), \
                patch("reportlab.lib.utils.ImageReader", side_effect=AssertionError("Image opened")), \
                patch("reportlab.platypus.Paragraph", wraps=Paragraph) as paragraphs:
            pdf = ratecards.to_pdf(card, company)

        self.assertTrue(pdf.startswith(b"%PDF"))
        plain = [Paragraph(call.args[0], call.args[1]).getPlainText()
                 for call in paragraphs.call_args_list]
        self.assertIn(card.account, plain[0])
        self.assertIn(company, plain[1])
        self.assertEqual(plain[2], card.note)
