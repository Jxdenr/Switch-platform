"""#379: a sender written in non-ASCII digits must reach the Client as an ASCII number, not '????'."""
from unittest import TestCase, expectedFailure

from sms.client_push import build_submits
from sms.smpp_server import message_head

ARABIC = "٤٤٧٧٠٠٩٠٠٠٠١"   # 447700900001 in Arabic-Indic digits


class SenderDigits(TestCase):
    def test_ascii_sender_unchanged(self):
        head = build_submits("447700900001", "447700900123", "hi")[0]
        self.assertEqual(head[1:3], bytes([1, 1]))
        self.assertIn(b"\x01\x01447700900001\x00", head)

    @expectedFailure  # #379
    def test_client_smsc_gets_ascii_digits(self):
        head = build_submits(ARABIC, "447700900123", "hi")[0]
        self.assertIn(b"\x01\x01447700900001\x00", head)

    @expectedFailure  # #379
    def test_bound_client_gets_ascii_digits(self):
        head = message_head(ARABIC, "447700900123", 0, 0)
        self.assertIn(b"\x01\x01447700900001\x00", head)
