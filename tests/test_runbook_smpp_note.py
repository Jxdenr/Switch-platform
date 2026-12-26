"""Keep the live SMPP address audit in the generated runbook."""
from django.test import SimpleTestCase

from core.runbook import markdown


class RunbookSmppNoteTests(SimpleTestCase):
    def test_live_deploy_note_lists_smpp_addresses(self):
        self.assertIn(
            "docker compose exec -T web python manage.py check_smpp_addresses",
            markdown(),
        )
