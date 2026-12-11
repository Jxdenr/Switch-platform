"""Bugs found by driving the test copy with an SMSC simulator (Dec 2026)."""
import struct
from decimal import Decimal

from django.test import TestCase

from tests.base import PortalMixin
from tests.test_wholesale import fields, world
from sms.smpp_server import alphabet, decode_text
from wholesale import engine, pdu as wpdu
from wholesale.models import ApiKey, OutboundMessage as M


def submit_body(sm, dcs=0, esm=0, tlvs=b""):
    return (b"\0" + bytes([5, 0]) + b"MyBank\0" + bytes([1, 1]) + b"447700900123\0" + bytes([esm, 0, 0])
            + b"\0\0" + bytes([1, 0, dcs, 0, len(sm)]) + sm + tlvs)


class ReceiptTextWithNulTests(PortalMixin, TestCase):
    """A vendor's receipt copies the start of the message into text:. For a UDH or UCS-2 message that
    holds NUL bytes, which Postgres refuses: the receipt was dropped and the message stayed SUBMITTED."""

    def setUp(self):
        world(self)
        self.m = engine.accept(self.cust_acc, fields()).message
        engine.vendor_accepted(self.m.pk, self.v1.pk, self.b1.pk, "555", Decimal("0.01"))

    def test_receipt_with_binary_text_is_stored(self):
        text = (b"id:555 sub:001 dlvrd:001 submit date:2612110907 done date:2612110908 stat:DELIVRD err:000 "
                b"text:\x05\x00\x03\xa1\x02\x01AB\x00H\x00i")
        rec = wpdu.parse_receipt(4, text, {})
        self.assertNotIn("\0", rec["raw"])
        self.assertEqual(engine.vendor_receipt(self.v1.pk, self.b1.pk, rec).pk, self.m.pk)
        self.m.refresh_from_db()
        self.assertEqual((self.m.status, self.m.stat), (M.DELIVERED, "DELIVRD"))
        self.assertNotIn("\0", self.m.dlr_raw)


class DataCodingTests(PortalMixin, TestCase):
    def setUp(self):
        world(self)

    def test_alphabet_follows_smpp_then_gsm_groups(self):
        for dcs, kind in ((0, "gsm"), (3, "8bit"), (4, "8bit"), (8, "ucs2"), (0x10, "gsm"), (0x18, "ucs2"),
                          (0x14, "8bit"), (0xF0, "gsm"), (0xF4, "8bit"), (0xE0, "ucs2")):
            self.assertEqual(alphabet(dcs), kind, hex(dcs))

    def test_ucs2_flash_message_is_accepted_not_0x08(self):
        sm = "Flash ✓".encode("utf-16-be")
        f = wpdu.parse_submit_raw(submit_body(sm, dcs=0x18))
        self.assertEqual(f["body"], "Flash ✓")
        r = engine.accept(self.cust_acc, f)
        self.assertEqual(r.status, engine.ROK)
        self.assertEqual(bytes(r.message.payload), sm)  # passed on unchanged
        self.assertEqual(r.message.data_coding, 0x18)

    def test_binary_message_never_puts_nul_in_body(self):
        self.assertNotIn("\0", decode_text(b"\x00\x01\x02ab", 4, 0))
        r = engine.accept(self.cust_acc, wpdu.parse_submit_raw(submit_body(b"\x00\x01\x02ab", dcs=4)))
        self.assertEqual(r.status, engine.ROK)


class SarConcatenationTests(TestCase):
    """Long messages sent with sar_ TLVs instead of a UDH lost the TLVs on the way to the vendor, so the
    handset got each part as a separate SMS."""

    def sar(self, ref, total, seq):
        return (struct.pack(">HHH", 0x020C, 2, ref) + struct.pack(">HHB", 0x020E, 1, total)
                + struct.pack(">HHB", 0x020F, 1, seq))

    def test_sar_parts_are_read(self):
        f = wpdu.parse_submit_raw(submit_body(b"part two", tlvs=self.sar(0xABCD, 3, 2)))
        self.assertEqual((f["part_ref"], f["part_num"], f["part_total"]), (0xABCD, 2, 3))
        self.assertEqual(f["body"], "part two")

    def test_sar_tlvs_go_on_to_the_vendor(self):
        body = wpdu.submit_sm("MyBank", 5, 0, "447700900123", 0, 0, b"part two", sar=(0xABCD, 2, 3))
        again = wpdu.parse_submit_raw(body)
        self.assertEqual((again["part_ref"], again["part_num"], again["part_total"]), (0xABCD, 2, 3))
        self.assertEqual(again["payload"], b"part two")

    def test_udh_parts_get_no_sar_tlvs(self):
        udh = bytes([5, 0, 3, 7, 2, 1]) + b"x"
        body = wpdu.submit_sm("MyBank", 5, 0, "447700900123", 0x40, 0, udh, sar=(7, 1, 2))
        self.assertNotIn(struct.pack(">H", 0x020C), body[-20:])
        self.assertTrue(body.endswith(udh))


class ApiCapAnswerTests(PortalMixin, TestCase):
    def setUp(self):
        world(self)

    def test_message_cap_answers_429_like_smpp_throttled(self):
        key = ApiKey.objects.create(account=self.cust_acc, title="live", tps=100)
        self.cust.daily_limit = 1
        self.cust.save()
        send = lambda: self.client.post("/api/wholesale/send/", {"to": "447700900123", "from": "MyBank", "text": "x"},
                                        HTTP_X_API_KEY=key.key)
        self.assertEqual(send().status_code, 200)
        r = send()
        self.assertEqual(r.status_code, 429, r.content)
        self.assertIn("Daily cap", r.json()["error"])
