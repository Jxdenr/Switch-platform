"""Long SMS in parts reach the Client as one message, and Suppliers can get delivery receipts back
(sms/parts.py, sms/receipts.py), over a real SMPP session."""
import asyncio
import threading
import time as _time
from datetime import timedelta

import smpplib.client
from django.test import TestCase, TransactionTestCase, override_settings
from django.utils import timezone

from crm.models import Account, HttpEndpoint, SmppUser
from sms import parts
from sms.models import Message
from sms.routing import receive
from tests.base import PortalMixin, stop_loop
from tests.test_statements_binds import setup_world

UDH = lambda ref, total, num: bytes([5, 0, 3, ref, total, num])  # noqa: E731


def wait_for(check, seconds=5):
    for _ in range(int(seconds * 10)):
        if check():
            return True
        _time.sleep(0.1)
    return False


class JoinPartsTests(PortalMixin, TestCase):
    def setUp(self):
        setup_world(self)
        self.ep = HttpEndpoint.objects.create(account=self.cli, title="hook", url="https://example.test/hook")

    def part(self, num, total=3, ref=7, text=None, at=None):
        return receive(source="Bank", destination="447700900100", body=text or f"<{num}>", part_ref=ref,
                       part_num=num, part_total=total, received_at=at)

    def test_parts_in_any_order_are_joined_into_part_one(self):
        self.part(3)
        self.part(1)
        self.assertEqual(Message.objects.filter(parts.deliverable()).count(), 0)  # still waiting for part 2
        self.part(2)
        ready = list(Message.objects.filter(parts.deliverable()))
        self.assertEqual(len(ready), 1)
        self.assertEqual((ready[0].part_num, ready[0].body), (1, "<1><2><3>"))
        self.assertEqual(Message.objects.filter(joined_into=ready[0]).count(), 2)
        self.assertEqual(Message.objects.count(), 3)  # still billed per part

    def test_delivery_result_covers_every_part(self):
        from unittest import mock
        for n in (1, 2):
            self.part(n, total=2)
        lead = Message.objects.get(part_num=1)
        with mock.patch("core.environment.outbound_allowed", return_value=True), \
                mock.patch("requests.post") as post:
            post.return_value.status_code = 200
            from sms.routing import forward
            forward(lead)
        self.assertEqual(post.call_args.kwargs["data"]["message"], "<1><2>")
        self.assertEqual(set(Message.objects.values_list("status", flat=True)), {Message.FORWARDED})

    def test_missing_part_lets_the_others_go_alone_after_the_wait(self):
        old = timezone.now() - timedelta(seconds=parts.WAIT_SECONDS + 5)
        self.part(1, at=old)
        self.part(2, at=old)
        self.assertEqual(Message.objects.filter(parts.deliverable()).count(), 2)

    def test_same_part_twice_is_passed_on_once(self):
        self.part(1, total=2)
        self.part(1, total=2)
        self.part(2, total=2)
        self.assertEqual(Message.objects.filter(parts.deliverable()).count(), 1)

    def test_different_reference_is_a_different_message(self):
        self.part(1, total=2, ref=1)
        self.part(2, total=2, ref=2)
        self.assertEqual(Message.objects.filter(parts.deliverable()).count(), 0)


class SmppServerMixin(PortalMixin):
    def setUp(self):
        setup_world(self)
        self.su = SmppUser.objects.create(account=self.sup, title="sup bind", username="supin", password="pw1")
        SmppUser.objects.create(account=self.cli, title="cli bind", username="cliout", password="pw2",
                                role=SmppUser.CLIENT)
        from sms.smpp_server import SmppServer
        self.loop = asyncio.new_event_loop()
        self.server = SmppServer("127.0.0.1", 0, poll=0.1)
        self.loop.run_until_complete(self.server.start())
        self.thread = threading.Thread(target=self.loop.run_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        asyncio.run_coroutine_threadsafe(self.server.stop(), self.loop).result(2)
        _time.sleep(0.2)
        stop_loop(self.loop, self.thread)

    def _client(self):
        c = smpplib.client.Client("127.0.0.1", self.server.port, timeout=5, allow_unknown_opt_params=True)
        c.connect()
        return c


@override_settings(FORWARD_MAX_ATTEMPTS=5)
class SmppLongSmsAndReceiptsTests(SmppServerMixin, TransactionTestCase):
    def send_long(self, sup, registered=1):
        resp = []
        sup.set_message_sent_handler(lambda pdu: resp.append(pdu))
        for num, text in ((1, b"Your one-time code is 4"), (2, b"21 and it expires soon.")):
            sup.send_message(source_addr_ton=5, source_addr="MyBank", dest_addr_ton=1,
                             destination_addr="447700900100", esm_class=0x40, data_coding=0,
                             short_message=UDH(9, 2, num) + text, registered_delivery=registered)
            sup.read_once()
        return resp

    def test_client_gets_one_message_and_supplier_a_receipt_per_part(self):
        Account.objects.filter(pk=self.sup.pk).update(send_receipts=True)
        received = []
        cli = self._client()
        cli.set_message_received_handler(lambda pdu: received.append(pdu))
        cli.bind_receiver(system_id="cliout", password="pw2")
        sup = self._client()
        receipts = []
        sup.set_message_received_handler(lambda pdu: receipts.append(pdu))
        sup.bind_transceiver(system_id="supin", password="pw1")
        resp = self.send_long(sup)
        self.assertEqual([r.status for r in resp], [0, 0])
        ids = {r.message_id.decode() for r in resp}
        cli.read_once()
        self.assertEqual(received[0].short_message, b"Your one-time code is 421 and it expires soon.")
        self.assertEqual(received[0].esm_class & 0x40, 0)  # the whole text, no header left in it
        self.assertTrue(wait_for(lambda: Message.objects.filter(status=Message.FORWARDED).count() == 2))
        sup.read_once()
        sup.read_once()
        self.assertEqual(len(receipts), 2)
        texts = [r.short_message.decode() for r in receipts]
        self.assertTrue(all("stat:DELIVRD" in t for t in texts), texts)
        self.assertEqual({r.receipted_message_id.decode().rstrip("\0") for r in receipts}, ids)
        self.assertTrue(wait_for(lambda: Message.objects.filter(receipt_state="sent").count() == 2))
        sup.unbind(); cli.unbind()
        sup.disconnect(); cli.disconnect()

    def test_no_receipts_unless_switched_on(self):
        sup = self._client()
        receipts = []
        sup.set_message_received_handler(lambda pdu: receipts.append(pdu))
        sup.bind_transceiver(system_id="supin", password="pw1")
        Message.objects.all().delete()
        receive(source="Bank", destination="447700900999", body="not allocated", smpp_username="supin",
                registered_delivery=True, channel="smpp")
        _time.sleep(0.5)
        self.assertEqual(receipts, [])
        self.assertEqual(Message.objects.filter(receipt_state="").count(), Message.objects.count())
        sup.unbind()
        sup.disconnect()

    def test_undeliverable_gets_undeliv(self):
        Account.objects.filter(pk=self.sup.pk).update(send_receipts=True)
        sup = self._client()
        receipts = []
        sup.set_message_received_handler(lambda pdu: receipts.append(pdu))
        sup.bind_transceiver(system_id="supin", password="pw1")
        from inventory.models import Number
        Number.objects.filter(number="447700900101").update(blocked=True)
        resp = []
        sup.set_message_sent_handler(lambda pdu: resp.append(pdu))
        sup.send_message(source_addr_ton=5, source_addr="MyBank", dest_addr_ton=1, destination_addr="447700900101",
                         short_message=b"hello", data_coding=0, registered_delivery=1)
        sup.read_once()
        sup.read_once()
        self.assertIn("stat:UNDELIV", receipts[0].short_message.decode())
        sup.unbind()
        sup.disconnect()


class RawSmpp:
    """A bare SMPP connection, for commands smpplib doesn't send (data_sm, query_sm, cancel_sm)."""

    def __init__(self, port):
        import socket
        self.sock = socket.create_connection(("127.0.0.1", port), timeout=5)
        self.seq = 0

    def request(self, cmd, body=b""):
        import struct
        self.seq += 1
        self.sock.sendall(struct.pack(">IIII", 16 + len(body), cmd, 0, self.seq) + body)
        while True:
            head = self._read(16)
            length, rcmd, status, seq = struct.unpack(">IIII", head)
            data = self._read(length - 16) if length > 16 else b""
            if seq == self.seq and rcmd & 0x80000000:
                return rcmd, status, data

    def _read(self, n):
        out = b""
        while len(out) < n:
            chunk = self.sock.recv(n - len(out))
            if not chunk:
                raise ConnectionError
            out += chunk
        return out

    def close(self):
        self.sock.close()


class SmppMoreCommandsTests(SmppServerMixin, TransactionTestCase):
    def test_data_sm_query_sm_and_cancel_sm(self):
        import struct
        c = RawSmpp(self.server.port)
        cmd, status, _ = c.request(0x09, b"supin\0pw1\0\0\x34\0\0\0")
        self.assertEqual((cmd, status), (0x80000009, 0))
        text = b"Code 777"
        body = (b"\0" + bytes([5, 0]) + b"MyBank\0" + bytes([1, 1]) + b"447700900100\0" + bytes([0, 1, 0])
                + struct.pack(">HH", 0x0424, len(text)) + text)
        cmd, status, data = c.request(0x103, body)
        self.assertEqual((cmd, status), (0x80000103, 0))
        mid = data.rstrip(b"\0").decode()
        m = Message.objects.get()
        self.assertEqual((str(m.uuid), m.body, m.registered_delivery), (mid, "Code 777", True))
        # query_sm: still on its way (no client bound yet), then delivered
        cmd, status, data = c.request(0x03, mid.encode() + b"\0\x05\x00MyBank\0")
        self.assertEqual((cmd, status), (0x80000003, 0))
        self.assertEqual(data[-2], 1)  # ENROUTE
        Message.objects.filter(pk=m.pk).update(status=Message.FORWARDED, forwarded_at=timezone.now())
        _, status, data = c.request(0x03, mid.encode() + b"\0\x05\x00MyBank\0")
        self.assertEqual(data[-2], 2)  # DELIVERED
        self.assertEqual(c.request(0x03, b"nope\0\x05\x00MyBank\0")[1], 0x67)
        # cancel_sm: answered with "cancel failed", not an unknown-command nack
        cmd, status, _ = c.request(0x08, b"\0" + mid.encode() + b"\0\x05\x00MyBank\0\x01\x01447700900100\0")
        self.assertEqual((cmd, status), (0x80000008, 0x11))
        c.request(0x06)
        c.close()
