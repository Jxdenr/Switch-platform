"""Two-way SMS on wholesale routes: a handset's reply (MO deliver_sm from a vendor) goes to the customer
whose message it answers, over their SMPP bind or to their HTTP key's Replies URL."""
import asyncio
import struct
import threading
import time as _time
from datetime import timedelta
from decimal import Decimal
from unittest import mock

import smpplib.client
from django.test import TestCase, TransactionTestCase, override_settings
from django.utils import timezone

from tests.base import PortalMixin, make_login, stop_loop
from tests.test_wholesale import FakeVendor, world
from crm.models import SmppUser
from sms.smpp_server import pdu
from wholesale import engine, pdu as wpdu
from wholesale.models import ApiKey, OutboundMessage as M, Reply, VendorBind


def mo_body(src="447700900123", dst="MyBank", text="Yes please", ucs2=False):
    sm = text.encode("utf-16-be") if ucs2 else text.encode()
    return (b"\0" + bytes([1, 1]) + src.encode() + b"\0" + bytes([5, 0]) + dst.encode() + b"\0"
            + bytes([0, 0, 0]) + b"\0\0" + bytes([0, 0, 8 if ucs2 else 0, 0, len(sm)]) + sm)


class ReplyPduTests(TestCase):
    def test_parse_and_build_round_trip(self):
        f = wpdu.parse_mo(mo_body(text="Oui merci ✓", ucs2=True))
        self.assertEqual((f["source"], f["destination"], f["data_coding"], f["body"]),
                         ("447700900123", "MyBank", 8, "Oui merci ✓"))
        again = wpdu.parse_mo(wpdu.build_mo(f["source"], f["destination"], 0, 8, f["payload"]))
        self.assertEqual((again["source"], again["destination"], again["body"], again["esm_class"]),
                         ("447700900123", "MyBank", "Oui merci ✓", 0))

    def test_long_reply_uses_message_payload(self):
        payload = b"x" * 300
        self.assertEqual(wpdu.parse_mo(wpdu.build_mo("447700900123", "MyBank", 0, 0, payload))["payload"], payload)

    def test_udh_reply_keeps_udhi(self):
        udh = bytes([5, 0, 3, 9, 2, 1]) + b"part one"
        f = wpdu.parse_mo(wpdu.build_mo("447700900123", "MyBank", 0x40, 0, udh))
        self.assertEqual((f["esm_class"] & 0x40, f["payload"], f["body"]), (0x40, udh, "part one"))


class ReplyMatchTests(PortalMixin, TestCase):
    def setUp(self):
        world(self)
        self.m = engine.accept(self.cust_acc, {"source": "MyBank", "destination": "447700900123", "payload": b"Hi",
                                               "body": "Hi", "registered_delivery": 1}).message
        engine.vendor_accepted(self.m.pk, self.v1.pk, self.b1.pk, "555", Decimal("0.01"))

    def reply(self, **kw):
        return engine.vendor_reply(self.v1.pk, self.b1.pk, wpdu.parse_mo(mo_body(**kw)))

    def test_long_reply_addresses_are_stored_clipped(self):
        reply = self.reply(src="x" * 30, dst="é" * 30)
        reply.refresh_from_db()
        self.assertEqual((reply.source, reply.destination, reply.state), ("x" * 21, "é" * 21, Reply.NO_MATCH))

    def test_arabic_handset_matches_before_storage(self):
        reply = self.reply(src="٤٤٧٧٠٠٩٠٠١٢٣")
        self.assertEqual((reply.source, reply.customer, reply.original, reply.state),
                         ("447700900123", self.cust_acc, self.m, Reply.PENDING))

    def test_latin1_address_and_mixed_decimal_digits(self):
        raw = mo_body(src="Handset", dst="Bank１２").replace(b"Handset", b"Caf\xe9")
        fields = wpdu.parse_mo(raw)
        self.assertEqual((fields["source"], fields["destination"]), ("Café", "Bank12"))

    def test_reply_goes_to_the_customer_that_sent_to_that_handset(self):
        r = self.reply(src="+447700900123", dst="mybank")
        self.assertEqual((r.customer, r.original, r.state, r.body), (self.cust_acc, self.m, Reply.PENDING, "Yes please"))
        self.assertEqual(r.tenant_id, self.tenant.pk)

    def test_vendor_rewrote_the_address_falls_back_to_the_vendor(self):
        r = self.reply(dst="447900000001")  # vendor's own long number
        self.assertEqual(r.customer, self.cust_acc)

    def test_unknown_handset_or_old_message_finds_nobody(self):
        r = self.reply(src="447700900999")
        self.assertEqual((r.customer, r.state), (None, Reply.NO_MATCH))
        M.objects.filter(pk=self.m.pk).update(created_at=timezone.now() - timedelta(days=8))
        self.assertEqual(self.reply().state, Reply.NO_MATCH)

    def test_http_customer_without_replies_url(self):
        key = ApiKey.objects.create(account=self.cust_acc, title="k")
        M.objects.filter(pk=self.m.pk).update(api_key=key)
        self.assertEqual(self.reply().state, Reply.NO_URL)
        ApiKey.objects.filter(pk=key.pk).update(reply_url="http://127.0.0.1:9/replies")
        r = self.reply()
        self.assertEqual((r.state, r.api_key), (Reply.PENDING, key))
        with mock.patch("requests.post") as post:
            post.return_value.status_code = 200
            self.assertEqual(engine.push_http_replies(), 1)
        sent = post.call_args.kwargs["data"]
        self.assertEqual((sent["from"], sent["to"], sent["text"], sent["reply_to_id"]),
                         ("447700900123", "MyBank", "Yes please", self.m.message_id))
        r.refresh_from_db()
        self.assertEqual((r.state, r.code), (Reply.SENT, "http:200"))

    def test_http_failure_is_retried_later(self):
        key = ApiKey.objects.create(account=self.cust_acc, title="k", reply_url="http://127.0.0.1:9/replies")
        M.objects.filter(pk=self.m.pk).update(api_key=key)
        r = self.reply()
        with mock.patch("requests.post") as post:
            post.return_value.status_code = 500
            engine.push_http_replies()
            r.refresh_from_db()
            self.assertEqual((r.state, r.code, r.attempts), (Reply.FAILED, "http:500", 1))
            self.assertEqual(engine.push_http_replies(), 0)  # waits before the next try

    def test_smpp_due_and_result(self):
        r = self.reply()
        self.assertEqual([x.pk for x in engine.due_replies(self.cust_acc.pk)], [r.pk])
        self.assertEqual(engine.due_replies(self.cust_acc.pk), [])  # sending
        engine.reply_result(r.pk, True, code="smpp:0x00")
        r.refresh_from_db()
        self.assertEqual(r.state, Reply.SENT)

    def test_replies_page(self):
        self.reply()
        self.reply(src="447700900999")
        self.client.force_login(make_login("boss", self.tenant))
        page = self.client.get("/wholesale/replies/")
        self.assertContains(page, "Passed on, retrying")
        self.assertContains(page, "Yes please", count=2)
        self.assertContains(page, "No supplier found")
        self.assertContains(page, 'class="pagehelp"')


class ReplyVendor(FakeVendor):
    """Accepts the message, sends its receipt, then a handset's reply (UCS-2)."""

    async def session(self, r, w):
        try:
            while True:
                length, cmd, status, seq = struct.unpack(">IIII", await r.readexactly(16))
                body = await r.readexactly(length - 16) if length > 16 else b""
                if cmd in (1, 2, 9):
                    w.write(pdu(cmd | 0x80000000, 0, seq, b"fake\0"))
                elif cmd == 0x15:
                    w.write(pdu(0x80000015, 0, seq))
                elif cmd == 4:
                    self.received.append(wpdu.parse_submit_raw(body))
                    w.write(pdu(0x80000004, 0, seq, b"ABC\0"))
                    await w.drain()
                    await asyncio.sleep(0.3)
                    w.write(pdu(5, 0, 100, mo_body(text="Stop ✋", ucs2=True)))
                await w.drain()
        except (asyncio.IncompleteReadError, ConnectionError):
            pass


class ReplyEndToEndTests(PortalMixin, TransactionTestCase):
    def setUp(self):
        world(self)
        SmppUser.objects.create(account=self.cust_acc, title="buyer", username="buyer", password="pw",
                                role=SmppUser.WHOLESALE)
        from sms.smpp_server import SmppServer
        from wholesale.router import Router
        self.loop = asyncio.new_event_loop()
        self.vendor = ReplyVendor()
        self.loop.run_until_complete(self.vendor.start())
        VendorBind.objects.filter(pk=self.b1.pk).update(port=self.vendor.port)
        VendorBind.objects.filter(pk=self.b2.pk).update(enabled=False)
        self.server = SmppServer("127.0.0.1", 0, poll=0.1)
        self.router = Router(poll=0.05, reload_every=0.5)
        self.loop.run_until_complete(self.server.start())
        self.loop.run_until_complete(self.router.start())
        self.thread = threading.Thread(target=self.loop.run_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        asyncio.run_coroutine_threadsafe(self.router.stop(), self.loop).result(2)
        asyncio.run_coroutine_threadsafe(self.server.stop(), self.loop).result(2)
        _time.sleep(0.2)
        stop_loop(self.loop, self.thread)

    def wait(self, cond, secs=8):
        end = _time.time() + secs
        while _time.time() < end:
            if cond():
                return True
            _time.sleep(0.05)
        return False

    def test_handset_reply_reaches_the_customers_bind(self):
        self.assertTrue(self.wait(lambda: VendorBind.objects.filter(bound=True).count() == 1))
        c = smpplib.client.Client("127.0.0.1", self.server.port, timeout=5, allow_unknown_opt_params=True)
        c.connect()
        got = []
        c.set_message_received_handler(lambda pdu: got.append(pdu))
        c.bind_transceiver(system_id="buyer", password="pw")
        c.send_message(source_addr_ton=5, source_addr="MyBank", dest_addr_ton=1, destination_addr="447700900123",
                       short_message=b"Reply STOP to opt out", registered_delivery=0)
        c.read_once()  # submit_sm_resp
        self.assertTrue(self.wait(lambda: Reply.objects.exists()))
        c.read_once()  # the reply as deliver_sm
        mo = got[0]
        self.assertEqual(mo.esm_class & 4, 0)  # not a receipt
        self.assertEqual((mo.source_addr, mo.destination_addr, mo.data_coding),
                         (b"447700900123", b"MyBank", 8))
        self.assertEqual(mo.short_message.decode("utf-16-be"), "Stop ✋")
        self.assertTrue(self.wait(lambda: Reply.objects.get().state == Reply.SENT))
        self.assertEqual(Reply.objects.get().code, "smpp:0x00")
        c.unbind()
        c.disconnect()
