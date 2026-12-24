"""#370: VOICE_OWN_IPS falls back to VOICE_PUBLIC_IP, and live warns when neither is set."""
import importlib
import os
from unittest import mock

from django.test import SimpleTestCase, override_settings

from core.checks import voice_own_ips


class VoiceOwnIps(SimpleTestCase):
    def load(self, **env):
        clean = {k: v for k, v in os.environ.items() if k not in ("VOICE_OWN_IPS", "VOICE_PUBLIC_IP")}
        with mock.patch.dict(os.environ, {**clean, **env}, clear=True):
            import switch.settings as s
            return importlib.reload(s).VOICE_OWN_IPS

    def tearDown(self):
        import switch.settings as s
        importlib.reload(s)

    def test_falls_back_to_public_ip(self):
        self.assertEqual(self.load(VOICE_PUBLIC_IP="15.235.120.18"), ["15.235.120.18"])

    def test_own_list_wins_and_blank_means_fallback(self):
        self.assertEqual(self.load(VOICE_OWN_IPS="1.2.3.4, 5.6.7.8", VOICE_PUBLIC_IP="9.9.9.9"), ["1.2.3.4", "5.6.7.8"])
        self.assertEqual(self.load(VOICE_OWN_IPS="", VOICE_PUBLIC_IP="9.9.9.9"), ["9.9.9.9"])
        self.assertEqual(self.load(), [])

    @override_settings(APP_ENV="production", VOICE_OWN_IPS=[])
    def test_live_warns_when_empty(self):
        self.assertEqual([w.id for w in voice_own_ips()], ["switch.W001"])

    @override_settings(APP_ENV="production", VOICE_OWN_IPS=["15.235.120.18"])
    def test_live_quiet_when_set(self):
        self.assertEqual(voice_own_ips(), [])

    @override_settings(APP_ENV="staging", VOICE_OWN_IPS=[])
    def test_test_copy_quiet(self):
        self.assertEqual(voice_own_ips(), [])
