"""Call records FreeSWITCH couldn't post are saved where the re-send loop looks for them."""
import re
from pathlib import Path

from django.test import SimpleTestCase

ROOT = Path(__file__).resolve().parent.parent / "deploy" / "freeswitch"


class CdrResendFolder(SimpleTestCase):
    def test_failed_cdrs_are_saved_where_they_are_resent_from(self):
        xml = (ROOT / "conf" / "freeswitch.xml").read_text()
        saved_to = re.search(r'name="err-log-dir"\s+value="([^"]+)"', xml).group(1).rstrip("/")
        script = (ROOT / "entrypoint.sh").read_text()
        resent_from = re.search(r"for f in (.+); do", script).group(1).split()
        self.assertIn(f"{saved_to}/*.json", resent_from)
