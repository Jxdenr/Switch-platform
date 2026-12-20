"""Voice outage found by the synthetic soak (#248)."""
from unittest import mock

from django.db import InterfaceError, OperationalError
from django.test import SimpleTestCase, override_settings

from tests.test_voice_switch import actions, fs_post


@override_settings(INGEST_TOKEN="synthetic")
class VoiceDatabaseRestart(SimpleTestCase):
    def test_database_outage_returns_a_congestion_dialplan(self):
        with mock.patch("voice.dialplan.authorise", side_effect=OperationalError("synthetic outage")) as route:
            response = self.client.post("/api/voice/dialplan/?token=synthetic", fs_post("442079460990"))
        route.assert_called_once()
        self.assertEqual(response.status_code, 200)
        steps = actions(response.content)
        self.assertIn(("set", "sip_rh_Reason=Q.850;cause=34"), steps)
        self.assertTrue(any(app == "respond" and data.startswith("503 ") for app, data in steps))
        self.assertNotIn("bridge", dict(steps))

    def test_closed_connection_refuses_without_disclosing_error_details(self):
        with mock.patch("voice.dialplan.authorise", side_effect=InterfaceError("synthetic detail")) as route:
            response = self.client.post("/api/voice/dialplan/?token=synthetic", fs_post("442079460990"))
        route.assert_called_once()
        self.assertNotContains(response, "synthetic detail")
        steps = actions(response.content)
        self.assertIn(("set", "switch_sip_code=503"), steps)
        self.assertIn(("set", "sip_rh_Reason=Q.850;cause=34"), steps)
        self.assertEqual(steps[-1][0], "respond")
        self.assertTrue(steps[-1][1].startswith("503 "))
        self.assertNotIn("bridge", dict(steps))
