"""Voice outage found by the synthetic soak (#248)."""
import unittest
from unittest import mock

from django.db import OperationalError
from django.test import SimpleTestCase, override_settings

from tests.test_voice_switch import actions, fs_post


@override_settings(INGEST_TOKEN="synthetic")
class VoiceDatabaseRestart(SimpleTestCase):
    @unittest.expectedFailure  # issue #248
    def test_database_outage_returns_a_congestion_dialplan(self):
        with mock.patch("voice.dialplan.authorise", side_effect=OperationalError("synthetic outage")) as route:
            response = self.client.post("/api/voice/dialplan/?token=synthetic", fs_post("442079460990"))
        route.assert_called_once()
        self.assertEqual(response.status_code, 200)
        steps = actions(response.content)
        self.assertIn(("set", "sip_rh_Reason=Q.850;cause=34"), steps)
        self.assertTrue(any(app == "respond" and data.startswith("503 ") for app, data in steps))
        self.assertNotIn("bridge", dict(steps))
