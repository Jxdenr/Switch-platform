"""Synthetic timing checks for the soak's SMPP refusal diagnostics."""
from django.test import SimpleTestCase

from wholesale.management.commands.soak_test import refusal_detail


class SoakTimingTests(SimpleTestCase):
    def test_request_spanning_restart_reports_both_times(self):
        detail = refusal_detail("Neighbour", 99.75, 8, 103.125, (100, 120))
        self.assertIn("0x08 after 3.375s", detail)
        self.assertIn("sent -0.250s, answered +3.125s", detail)

    def test_no_restart_has_no_offset(self):
        self.assertEqual(refusal_detail("Stream", 1, 88, 1.5, None),
                         "Stream submit_sm_resp 0x58 after 0.500s")
