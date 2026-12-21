"""Synthetic examples for the secret guard. No real credentials are used."""
import unittest
from unittest.mock import patch

from tests.check_secrets import findings, scan


class SecretGuardTests(unittest.TestCase):
    def test_detects_common_formats_without_returning_values(self):
        samples = [
            b"-----BEGIN " + b"RSA PRIVATE KEY-----",
            b"sk-" + b"ant-" + b"x" * 24,
            b"sk_" + b"live_" + b"x" * 24,
            b"AK" + b"IA" + b"A" * 16,
            b"1" * 9 + b":" + b"x" * 35,
        ]
        for sample in samples:
            with self.subTest(kind=sample[:3]):
                hits = list(findings("example.txt", sample))
                self.assertTrue(hits)
                self.assertNotIn(sample.decode(), str(hits))

    def test_env_files_and_placeholder_examples(self):
        self.assertTrue(list(findings("nested/.env", b"")))
        self.assertTrue(list(findings(".env.local", b"")))
        self.assertFalse(list(findings(".env.example", b"SECRET_KEY=placeholder")))
        self.assertFalse(list(findings("deploy/staging.env.example", b"SECRET_KEY=placeholder")))
        self.assertTrue(list(findings(".env.example", b"sk-" + b"ant-" + b"x" * 24)))

    def test_pr_diff_checks_added_lines_without_printing_keys(self):
        fake_key = b"sk-" + b"ant-" + b"x" * 24
        diff = b"--- a/file\n+++ b/file\n@@ -1 +1 @@\n-" + fake_key + b"\n+" + fake_key + b"\n"
        with patch("tests.check_secrets.git", side_effect=[b"", diff]):
            hits = list(scan("a" * 40))
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0][0], "PR diff")
        self.assertNotIn(fake_key.decode(), str(hits))

    def test_rejects_invalid_base(self):
        with patch("tests.check_secrets.git", return_value=b""):
            with self.assertRaises(ValueError):
                list(scan("--help"))

    def test_telegram_suffix_may_end_in_hyphen(self):
        token = b"1" * 9 + b":" + b"A" * 34 + b"-"
        self.assertTrue(list(findings("sample.txt", token)))
        self.assertTrue(list(findings("sample.txt", token + b" ")))
        self.assertFalse(list(findings("sample.txt", token + b"A")))

    def test_filenames_are_escaped_for_ci_output(self):
        from tests.check_secrets import format_finding

        message = format_finding(("bad\nname\x1b", 2, "private key"))
        self.assertNotIn("\n", message)
        self.assertNotIn("\x1b", message)
        self.assertIn("\\n", message)
