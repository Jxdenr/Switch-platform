"""Synthetic monotonic timestamps for the SMPP soak restart boundary (#306)."""
from unittest import TestCase

from wholesale.management.commands.soak_test import outside_restart


class RefusalWindowTests(TestCase):
    windows = {"db-restart": (100, 120), "recovery": (120.25, 140.25)}

    def test_in_flight_at_restart(self):
        self.assertEqual(outside_restart([(99.993, 0x08, 100.178)], self.windows), [])

    def test_only_answers_during_the_outage_are_exempt(self):
        before = (99.8, 0x08, 99.999)
        at_start = (99.9, 0x08, 100)
        during = (101, 0x08, 101.1)
        before_recovery = (119, 0x08, 120.249)
        at_recovery = (119, 0x08, 120.25)
        after = (119, 0x08, 120.3)
        spanning = (99, 0x08, 121)
        rows = [before, at_start, during, before_recovery, at_recovery, after, spanning]
        self.assertEqual(outside_restart(rows, self.windows), [before, at_recovery, after, spanning])

    def test_no_recovery_phase_uses_restart_end(self):
        rows = [(119, 0x08, 119.9), (119, 0x08, 120)]
        self.assertEqual(outside_restart(rows, {"db-restart": (100, 120)}), rows[1:])

    def test_no_restart_fails_every_refusal(self):
        rows = [(99, 0x08, 101), (102, 0x08, 103)]
        self.assertEqual(outside_restart(rows, {}), rows)
