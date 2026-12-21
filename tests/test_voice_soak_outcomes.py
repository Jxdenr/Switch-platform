"""Synthetic voice soak outcomes at both edges of a database restart."""
from unittest import TestCase
from unittest.mock import patch

from wholesale.voice_soak import ANSWERED, CARRIED, route_ok, setup_call, setup_outcome


class VoiceSoakOutcomes(TestCase):
    def test_boundary_accepts_only_the_expected_route_or_clean_refusal(self):
        for expected in ("direct", "carried", "refused"):
            for outcome in ("direct", "carried", "refused", "wrong-bridge", "http-500", "http-0", "http-200"):
                with self.subTest(expected=expected, outcome=outcome):
                    allowed = outcome in (expected, "refused")
                    self.assertEqual(route_ok(expected, outcome, "outage"), allowed)
                    self.assertEqual(route_ok(expected, outcome, "steady", crossed_restart=True), allowed)
                    for state in ("steady", "recovery"):
                        self.assertEqual(route_ok(expected, outcome, state), outcome == expected)

    def test_clean_refusal_requires_both_codes_and_no_bridge(self):
        reason = {"sip_rh_Reason": "Q.850;cause=34"}
        refused = [("respond", "503 Service Unavailable")]
        self.assertEqual(setup_outcome(ANSWERED, refused, reason), "refused")
        self.assertEqual(setup_outcome(ANSWERED, refused, {}), "http-200")
        self.assertEqual(setup_outcome(ANSWERED, [("respond", "404")], reason), "http-200")
        self.assertEqual(setup_outcome(ANSWERED, refused + [("bridge", "unexpected")], reason), "wrong-bridge")

    def test_bridge_destination_and_order_matter_during_outage(self):
        variables = {"switch_onward_supplier": "1"}
        first = ("bridge", f"sofia/external/{CARRIED}@127.0.0.1:5999")
        last = ("bridge", f"sofia/external/{CARRIED}@127.0.0.1:5092")
        self.assertEqual(setup_outcome(CARRIED, [first, last], variables), "carried")
        self.assertEqual(setup_outcome(CARRIED, [last, first], variables), "wrong-bridge")
        self.assertEqual(setup_outcome(ANSWERED, [last], {}), "wrong-bridge")
        direct = ("bridge", f"sofia/external/{ANSWERED}@127.0.0.1:5092")
        self.assertEqual(setup_outcome(ANSWERED, [direct], {}), "direct")

    def test_http_failure_cannot_be_a_clean_refusal(self):
        with patch("wholesale.voice_soak.post", return_value=(500, b"")):
            self.assertEqual(setup_call("synthetic", ANSWERED)[1], "http-500")
