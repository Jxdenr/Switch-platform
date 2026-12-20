"""Keep the assistant's platform guide aligned with the portal's terminology."""
import re
from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase


class AssistantGuideTermsTests(SimpleTestCase):
    def test_money_and_connection_terms(self):
        guide = (Path(settings.BASE_DIR) / "docs" / "platform-knowledge.md").read_text()
        self.assertIsNone(re.search(r"\bdue\s+(in|out)\b", guide, re.IGNORECASE))
        self.assertIn("Margin = Money in − Money out.", guide)
        self.assertIn("Wholesale SMS (Suppliers send traffic, Clients receive it)", guide)
        self.assertIn("status we gave the Supplier", guide)
        self.assertNotIn("status we gave the customer", guide)
        self.assertIn("split by percentage", guide)
        self.assertIn("submit_sm_resp", guide)
        self.assertIn("set_route_vendor", guide)  # Tool identifiers remain unchanged.
