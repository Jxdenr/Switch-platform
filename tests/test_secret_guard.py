"""Synthetic examples for the secret guard. No real credentials are used."""
import unittest

from tests.check_secrets import findings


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
