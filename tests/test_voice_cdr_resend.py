"""Call records FreeSWITCH couldn't post are saved where the re-send loop looks for them."""
import base64
import re
import subprocess
from pathlib import Path

from django.test import SimpleTestCase, override_settings

ROOT = Path(__file__).resolve().parent.parent / "deploy" / "freeswitch"


class CdrResendFolder(SimpleTestCase):
    def test_failed_cdrs_are_saved_where_they_are_resent_from(self):
        xml = (ROOT / "conf" / "freeswitch.xml").read_text()
        saved_to = re.search(r'name="err-log-dir"\s+value="([^"]+)"', xml).group(1).rstrip("/")
        script = (ROOT / "entrypoint.sh").read_text()
        resent_from = re.search(r"for f in (.+); do", script).group(1).split()
        self.assertIn(f"{saved_to}/*.json", resent_from)


class CdrLogSafety(SimpleTestCase):
    def test_no_credentials_in_cdr_urls_or_curl_diagnostics(self):
        xml = (ROOT / "conf" / "freeswitch.xml").read_text().split('name="json_cdr.conf"', 1)[1].split("</configuration>", 1)[0]
        self.assertIn('name="url" value="$${switch_web}/ingest/freeswitch/"', xml)
        self.assertIn('name="auth-scheme" value="basic"', xml)
        self.assertIn('name="cred" value="cdr:$${ingest_token}"', xml)
        retry = (ROOT / "entrypoint.sh").read_text()
        self.assertIn('--user "cdr:$INGEST_TOKEN"', retry)
        self.assertIn('"$SWITCH_WEB/ingest/freeswitch/" 2>/dev/null', retry)
        self.assertNotRegex(xml + retry, r"(?i)[?&]token=")
        for line in retry.splitlines():
            if re.match(r"\s*(echo|printf)\b", line):
                self.assertNotRegex(line, r"(?i)token=|INGEST_TOKEN")

    def test_console_and_archive_scrub_old_urls(self):
        for script, source in [(ROOT / "entrypoint.sh", "tail -n 0 -F"),
                               (ROOT.parents[1] / "scripts/deploy.sh", "docker compose logs")]:
            with self.subTest(script=script):
                pipe = script.read_text().split(source, 1)[1].split("|", 1)[1].strip()
                program = re.match(r"LC_ALL=C awk '([^']+)'", pipe).group(1)
                data = "post failed ?token=fake-one&fs=?uuid=x\nok\nTOKEN=fake-two token=fake-three\n"
                result = subprocess.run(["awk", program], input=data, text=True, capture_output=True, check=True)
                self.assertEqual(result.stdout, "post failed ?[credential redacted]\nok\n[credential redacted]\n")
                self.assertEqual(result.stderr, "")

    @override_settings(INGEST_TOKEN="synthetic-only")
    def test_basic_and_legacy_auth_before_parsing(self):
        def post(header="", query=""):
            return self.client.post("/ingest/freeswitch/" + query, data=b"{", content_type="application/json",
                                    HTTP_AUTHORIZATION=header).status_code

        good = "Basic " + base64.b64encode(b"cdr:synthetic-only").decode()
        self.assertEqual(post(good, "?uuid=synthetic"), 400)
        self.assertEqual(post(query="?token=synthetic-only"), 400)
        self.assertEqual(post(), 403)
        self.assertEqual(post("Basic invalid", "?token=synthetic-only"), 403)
        self.assertEqual(post("Basic " + base64.b64encode(b"other:synthetic-only").decode()), 403)
