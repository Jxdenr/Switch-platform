"""Clients whose platform wants us to bind to THEM: we connect out and send their SMS as submit_sm."""
import asyncio
import struct
import threading
import time as _time
from decimal import Decimal

from django.core.management import call_command
from django.test import SimpleTestCase, TestCase, TransactionTestCase, override_settings

from core.models import Country, Currency, PaymentTerms, TimeOfDay
from crm.models import Account, ClientSmsc, HttpEndpoint, SmppUser
from inventory import services
from inventory.models import BillingGroup, BillingGroupRate, Number
from monitor.models import BindEvent
from sms.client_push import PushManager, build_submit
from sms.models import Message
from sms.routing import receive
from sms.smpp_server import parse_submit, pdu
from tests.base import PortalMixin, make_login, stop_loop


def world(t):
    call_command("seed_lookups", verbosity=0)
    t.terms = PaymentTerms.objects.get(title="30/45")
    t.sup = Account.objects.create(title="Sup", is_supplier=True)
    t.cust = Account.objects.create(title="Dream", is_client=True)
    SmppUser.objects.create(account=t.sup, title="s", username="supbind", password="x")
    t.their_login = SmppUser.objects.create(account=t.cust, title="their bind", username="dream1", password="pw",
                                            role=SmppUser.CLIENT)
    g = BillingGroup.objects.create(supplier=t.sup, title="UK", country=Country.objects.get(name="United Kingdom"),
                                    currency=Currency.objects.get(code="GBP"))
    BillingGroupRate.objects.create(billing_group=g, slot=1, payment_terms=t.terms,
                                    time_of_day=TimeOfDay.objects.get(title="All Times"),
                                    rate_in=Decimal("0.02"), rate_out=Decimal("0.015"))
    services.add_numbers(g, ["447378195842", "447378195891"])
    services.allocate(Number.objects.all(), t.cust, t.terms)


class FakeClientServer:
    """The client's own SMPP server: accepts our bind (or refuses it) and answers submit_sm."""

    def __init__(self, bind_status=0, submit_status=0):
        self.bind_status, self.submit_status = bind_status, submit_status
        self.binds, self.received = [], []

    async def start(self):
        self.server = await asyncio.start_server(self.session, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]

    async def session(self, r, w):
        try:
            while True:
                length, cmd, status, seq = struct.unpack(">IIII", await r.readexactly(16))
                body = await r.readexactly(length - 16) if length > 16 else b""
                if cmd in (1, 2, 9):
                    sid, _, rest = body.partition(b"\0")
                    self.binds.append((cmd, sid.decode(), rest.partition(b"\0")[0].decode()))
                    w.write(pdu(cmd | 0x80000000, self.bind_status, seq, b"theirs\0"))
                elif cmd == 0x15:
                    w.write(pdu(0x80000015, 0, seq))
                elif cmd == 4:
                    self.received.append(parse_submit(body))
                    w.write(pdu(0x80000004, self.submit_status, seq, b"abc\0"))
                    # a receipt they send back: we must acknowledge it
                    w.write(pdu(5, 0, 77, b"\0" + bytes([1, 1]) + b"1\0" + bytes([1, 1]) + b"2\0"
                                + bytes([4, 0, 0]) + b"\0\0" + bytes([0, 0, 0, 0, 0])))
                elif cmd == 6:
                    w.write(pdu(0x80000006, 0, seq))
                await w.drain()
        except (asyncio.IncompleteReadError, ConnectionError):
            pass


class RoutingTests(PortalMixin, TestCase):
    def setUp(self):
        world(self)

    def test_without_a_client_smsc_sms_go_over_their_bind_to_us(self):
        m = receive(smpp_username="supbind", source="Bank", destination="447378195842", body="code 1")
        self.assertEqual((m.client_bind, m.client_smsc, m.status), (self.their_login, None, Message.RECEIVED))

    def test_client_smsc_wins_over_their_bind_to_us(self):
        c = ClientSmsc.objects.create(account=self.cust, title="Dream server", host="203.0.113.9",
                                      username="Konekta720", password="Mkmahir7")
        m = receive(smpp_username="supbind", source="Bank", destination="447378195842", body="code 1")
        self.assertEqual((m.client_smsc, m.client_bind, m.status), (c, None, Message.RECEIVED))
        self.assertEqual(m.delivered_via, "SMPP")

    def test_switched_off_client_smsc_falls_back_to_their_bind(self):
        ClientSmsc.objects.create(account=self.cust, title="x", host="203.0.113.9", username="u", password="p",
                                  enabled=False)
        m = receive(smpp_username="supbind", source="Bank", destination="447378195842", body="code 1")
        self.assertEqual(m.client_bind, self.their_login)

    def test_http_endpoint_still_comes_first(self):
        HttpEndpoint.objects.create(account=self.cust, title="hook", url="https://example.com/h")
        ClientSmsc.objects.create(account=self.cust, title="x", host="203.0.113.9", username="u", password="p")
        m = receive(smpp_username="supbind", source="Bank", destination="447378195842", body="code 1")
        self.assertIsNone(m.client_smsc)
        self.assertIsNotNone(m.http_endpoint)

    def test_submit_sm_body(self):
        f = parse_submit(build_submit("+447700900123", "447378195842", "Your code is 1234"))
        self.assertEqual((f["source"], f["source_ton"], f["destination"], f["body"]),
                         ("447700900123", 1, "447378195842", "Your code is 1234"))
        self.assertEqual(parse_submit(build_submit("WhatsApp", "447378195842", "x"))["source_ton"], 5)
        self.assertEqual(parse_submit(build_submit("Bank", "1", "Код 1234"))["body"], "Код 1234")


class PanelTests(PortalMixin, TestCase):
    def setUp(self):
        world(self)
        self.client.force_login(make_login("owner", self.tenant))

    def test_add_from_the_account_page(self):
        r = self.client.get(f"/accounts/{self.cust.pk}/")
        self.assertContains(r, "Client SMSC")
        r = self.client.post(f"/accounts/{self.cust.pk}/client-smsc/new/", {
            "title": "Dream server", "host": "192.3.195.126", "port": 2775, "username": "Konekta720",
            "password": "Mkmahir7", "transceiver": "on", "tps": 10, "enabled": "on"})
        self.assertEqual(r.status_code, 302)
        c = ClientSmsc.objects.get()
        self.assertEqual((c.host, c.username, c.tps, c.transceiver), ("192.3.195.126", "Konekta720", 10, True))

    def test_long_password_refused(self):
        r = self.client.post(f"/accounts/{self.cust.pk}/client-smsc/new/", {
            "title": "x", "host": "h", "port": 2775, "username": "u", "password": "Mkmahir72", "tps": 10})
        self.assertContains(r, "SMPP allows a password of 8 characters at most")


# The synthetic SMPP carrier listens on loopback only.
@override_settings(APP_ENV="production", OUTBOUND_ALLOW_HOSTS=["127.0.0.1"])
class LiveLinkTests(PortalMixin, TransactionTestCase):
    def setUp(self):
        world(self)
        self.loop = asyncio.new_event_loop()
        self.thread = None

    def start(self, fake, **smsc):
        self.loop.run_until_complete(fake.start())
        self.smsc = ClientSmsc.objects.create(account=self.cust, title="Dream server", host="127.0.0.1",
                                              port=fake.port, username="Konekta720", password="Mkmahir7", **smsc)
        self.push = PushManager(reload_every=0.3)
        self.loop.run_until_complete(self._start())
        self.thread = threading.Thread(target=self.loop.run_forever, daemon=True)
        self.thread.start()

    async def _start(self):
        self.push.start()

    def tearDown(self):
        if self.thread:
            asyncio.run_coroutine_threadsafe(self.push.stop(), self.loop).result(3)
            _time.sleep(0.1)
            stop_loop(self.loop, self.thread)

    def wait(self, cond, secs=8):
        end = _time.time() + secs
        while _time.time() < end:
            if cond():
                return True
            _time.sleep(0.05)
        return False

    def test_binds_sends_and_records(self):
        fake = FakeClientServer()
        self.start(fake)
        self.assertTrue(self.wait(lambda: ClientSmsc.objects.get().bound))
        self.assertEqual(fake.binds[0], (9, "Konekta720", "Mkmahir7"))  # transceiver, their login
        ev = BindEvent.objects.get(kind="client_smsc")
        self.assertEqual(ev.event, "up")
        for i in range(3):
            receive(smpp_username="supbind", source="WhatsApp", destination="447378195842", body=f"code {i}")
        self.assertTrue(self.wait(lambda: Message.objects.filter(status=Message.FORWARDED).count() == 3))
        self.assertEqual(sorted(m["body"] for m in fake.received), ["code 0", "code 1", "code 2"])
        m = Message.objects.first()
        self.assertEqual((m.client_code, m.forwarded_at is not None), ("smpp:0x00", True))

    def test_refused_submit_is_failed_with_the_code(self):
        fake = FakeClientServer(submit_status=0x45)
        self.start(fake)
        receive(smpp_username="supbind", source="Bank", destination="447378195842", body="x")
        self.assertTrue(self.wait(lambda: Message.objects.filter(status=Message.FAILED).exists()))
        m = Message.objects.get()
        self.assertEqual(m.client_code, "smpp:0x45")
        self.assertIn("refused", m.last_error)

    def test_refused_bind_says_why(self):
        fake = FakeClientServer(bind_status=0x0E)
        self.start(fake)
        self.assertTrue(self.wait(lambda: "wrong password" in ClientSmsc.objects.get().last_error))
        self.assertFalse(ClientSmsc.objects.get().bound)

    def test_transmitter_and_speed_limit(self):
        fake = FakeClientServer()
        self.start(fake, transceiver=False, tps=2)
        self.assertTrue(self.wait(lambda: ClientSmsc.objects.get().bound))
        self.assertEqual(fake.binds[0][0], 2)
        t0 = _time.time()
        for i in range(6):
            receive(smpp_username="supbind", source="Bank", destination="447378195891", body=f"m{i}")
        self.assertTrue(self.wait(lambda: Message.objects.filter(status=Message.FORWARDED).count() == 6))
        self.assertGreaterEqual(_time.time() - t0, 1.5)  # 6 at 2 per second, first 2 at once

    def test_switching_off_disconnects(self):
        fake = FakeClientServer()
        self.start(fake)
        self.assertTrue(self.wait(lambda: ClientSmsc.objects.get().bound))
        ClientSmsc.objects.update(enabled=False)
        self.assertTrue(self.wait(lambda: not ClientSmsc.objects.get().bound))
        self.assertTrue(BindEvent.objects.filter(kind="client_smsc", event="down").exists())


class TestCopyTests(PortalMixin, TransactionTestCase):
    @override_settings(APP_ENV="staging", OUTBOUND_ALLOW_HOSTS=[])
    def test_test_copy_never_connects_to_a_real_client(self):
        world(self)
        c = ClientSmsc.objects.create(account=self.cust, title="x", host="192.3.195.126", username="u", password="p")
        push = PushManager(reload_every=10)

        async def go():
            push.start()
            await asyncio.sleep(0.5)
            await push.stop()
        asyncio.run(go())
        c.refresh_from_db()
        self.assertFalse(c.bound)
        self.assertIn("not sent to", c.last_error)


class LongSmsInParts(SimpleTestCase):
    """Long SMS go to Clients as concatenated parts, never as one oversized PDU or message_payload."""

    def test_sizes(self):
        from sms.smpp_server import PartTracker, client_parts
        self.assertEqual(len(client_parts("a" * 160)), 1)
        parts = client_parts("a" * 161, ref=7)
        self.assertEqual([len(sm) - 6 for _, _, sm in parts], [153, 8])
        self.assertTrue(all(esm == 0x40 and sm[:6] == bytes([5, 0, 3, 7, 2, i + 1]) for i, (_, esm, sm) in enumerate(parts)))
        self.assertEqual(len(client_parts("я" * 70)), 1)
        emoji = "x" + "😀" * 40  # 81 UTF-16 units: a cut at 67 would split a surrogate pair
        parts = client_parts(emoji)
        self.assertEqual("".join(sm[6:].decode("utf-16-be") for _, _, sm in parts), emoji)

        t = PartTracker()
        t.sent(1, 3)
        self.assertEqual([t.answer(1, "ok"), t.answer(1, "ok"), t.answer(1, "ok")], [None, None, "ok"])
        t.sent(2, 3)
        self.assertEqual([t.answer(2, "ok"), t.answer(2, "fail"), t.answer(2, "ok")], [None, "fail", None])
