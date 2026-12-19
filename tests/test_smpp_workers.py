"""Several SMPP server processes on one port (SMPP_WORKERS): bind state counted across processes,
receipts claimed once, speed limits shared, and answers that come after we stopped waiting."""
import asyncio
import threading
import time as _time
from datetime import timedelta
from unittest import mock

import smpplib.client
from django.test import TestCase, TransactionTestCase
from django.utils import timezone

from crm.models import Account, SmppUser
from sms import smpp_server
from sms.smpp_server import DELIVER_SM, RESP, ROK, Session, SmppServer
from tests.base import PortalMixin, stop_loop
from tests.test_wholesale import world
from wholesale import engine
from wholesale.models import OutboundMessage as M


def start(server):
    loop = asyncio.new_event_loop()
    loop.run_until_complete(server.start())
    t = threading.Thread(target=loop.run_forever, daemon=True)
    t.start()
    return loop, t


def bind(port, username="supin", password="pw1"):
    c = smpplib.client.Client("127.0.0.1", port, timeout=5, allow_unknown_opt_params=True)
    c.connect()
    c.bind_transceiver(system_id=username, password=password)
    return c


def wait_for(check, seconds=5):
    for _ in range(int(seconds * 20)):
        if check():
            return True
        _time.sleep(0.05)
    return check()


class TwoProcessesTests(PortalMixin, TransactionTestCase):
    """Two SmppServer objects with one database behave like two processes behind SO_REUSEPORT."""

    def setUp(self):
        self.acc = Account.objects.create(title="Sup", is_supplier=True)
        self.user = SmppUser.objects.create(account=self.acc, title="sup bind", username="supin", password="pw1")
        self.a, self.b = SmppServer("127.0.0.1", 0, poll=0.1), SmppServer("127.0.0.1", 0, poll=0.1)
        self.la, self.ta = start(self.a)
        self.lb, self.tb = start(self.b)

    def tearDown(self):
        for srv, loop, t in ((self.a, self.la, self.ta), (self.b, self.lb, self.tb)):
            asyncio.run_coroutine_threadsafe(srv.stop(), loop).result(2)
        _time.sleep(0.2)
        stop_loop(self.la, self.ta)
        stop_loop(self.lb, self.tb)

    def state(self):
        u = SmppUser.objects.get(pk=self.user.pk)
        return u.bound, u.open_sessions

    def test_login_stays_bound_until_its_last_connection_in_any_process_closes(self):
        ca, cb = bind(self.a.port), bind(self.b.port)
        self.assertTrue(wait_for(lambda: self.state() == (True, 2)))
        ca.unbind()
        ca.disconnect()
        self.assertTrue(wait_for(lambda: self.state() == (True, 1)))
        cb.unbind()
        cb.disconnect()
        self.assertTrue(wait_for(lambda: self.state() == (False, 0)))
        from monitor.models import BindEvent
        self.assertEqual(list(BindEvent.objects.order_by("pk").values_list("event", flat=True)), ["up", "down"])


class ReusePortTests(TestCase):
    def test_two_servers_share_one_port(self):
        a = SmppServer("127.0.0.1", 0, reuse_port=True)
        la, ta = start(a)
        b = SmppServer("127.0.0.1", a.port, reuse_port=True)
        lb, tb = start(b)  # would fail with "address already in use" without SO_REUSEPORT
        self.assertEqual(a.port, b.port)
        for srv, loop, t in ((a, la, ta), (b, lb, tb)):
            asyncio.run_coroutine_threadsafe(srv.stop(), loop).result(2)
            loop.call_soon_threadsafe(loop.stop)
            t.join(2)


class ClaimTests(PortalMixin, TestCase):
    def setUp(self):
        world(self)
        r = engine.accept(self.cust_acc, dict(source="Bank", destination="447700900123", payload=b"hi", body="hi",
                                              registered_delivery=1))
        self.msg = r.message
        M.objects.filter(pk=self.msg.pk).update(dlr_state=M.DLR_PENDING, done_at=timezone.now(), stat="DELIVRD")

    def test_a_receipt_is_claimed_by_one_process_only(self):
        stale = M.objects.get(pk=self.msg.pk)  # what a second process read a moment ago
        self.assertEqual([m.pk for m in engine.due_dlrs(self.cust_acc.pk)], [self.msg.pk])
        self.assertFalse(engine.claim_dlr(stale, timezone.now()))
        self.assertEqual(engine.due_dlrs(self.cust_acc.pk), [])


class FakeWriter:
    def __init__(self):
        self.sent = []

    def write(self, data):
        self.sent.append(data)

    async def drain(self):
        pass

    def get_extra_info(self, name):
        return ("127.0.0.1", 1)

    def close(self):
        pass


class LateAnswerTests(TestCase):
    def test_answer_after_timeout_still_marks_the_receipt_sent(self):
        async def run():
            s = Session(SmppServer(), None, FakeWriter())
            s.dlr_inflight[7] = (42, asyncio.get_running_loop().time() - smpp_server.DELIVERY_TIMEOUT - 1)
            with mock.patch.object(smpp_server, "wholesale_dlr_result", mock.AsyncMock()) as result:
                await s.deliver_pending()
                result.assert_awaited_once_with(42, False, "No deliver_sm_resp from supplier", "net:noresp")
                self.assertEqual(s.dlr_inflight, {})
                result.reset_mock()
                await s.handle(DELIVER_SM | RESP, ROK, 7, b"")
                result.assert_awaited_once_with(42, True, "", smpp_server.smpp_key(ROK))
                self.assertEqual(s.late, {})

        asyncio.run(run())

    def test_answer_arriving_mid_check_does_not_crash(self):
        """Used to raise KeyError when the answer removed the entry while we were awaiting."""
        async def run():
            s = Session(SmppServer(), None, FakeWriter())
            old = asyncio.get_running_loop().time() - smpp_server.DELIVERY_TIMEOUT - 1
            s.dlr_inflight = {1: (10, old), 2: (11, old)}

            async def answer_other(mid, *a):
                s.dlr_inflight.pop(2, None)  # the other one's answer was handled meanwhile

            with mock.patch.object(smpp_server, "wholesale_dlr_result", side_effect=answer_other):
                await s.deliver_pending()
            self.assertEqual(set(s.late), {1})

        asyncio.run(run())


class ShareTests(TestCase):
    def test_speed_limit_is_split_by_where_the_connections_are(self):
        srv = SmppServer()
        user = mock.Mock(pk=5)
        mine = Session(srv, None, FakeWriter())
        mine.user, mine.tps = user, 40
        srv.sessions.add(mine)
        self.assertEqual(srv.share(5), 1.0)  # counts not read yet: assume it's all here
        srv.totals = {5: 4}  # 4 connections in all processes, 1 of them here
        self.assertEqual(srv.share(5), 0.25)
        srv.totals = {5: 1}
        self.assertEqual(srv.share(5), 1.0)


class NumbersClaimTests(PortalMixin, TransactionTestCase):
    def setUp(self):
        super().setUp()
        from sms.models import Message
        account = Account.objects.create(title="Synthetic Client", is_client=True)
        self.user = SmppUser.objects.create(account=account, role=SmppUser.CLIENT, title="rx",
                                            username="claimrx", password="test123")
        self.sms = Message.objects.create(client=account, client_bind=self.user, received_at=timezone.now(),
                                          source="Test", destination="447700900001", body="Synthetic")

    async def test_repeated_disconnects_exhaust_numbers_attempts(self):
        from django.conf import settings
        from sms.models import Message
        for attempt in range(1, settings.FORWARD_MAX_ATTEMPTS + 1):
            rows = await smpp_server.due_for(self.user.pk, [])
            self.assertEqual([row[0] for row in rows], [self.sms.pk])
            await smpp_server.delivery_result(self.sms.pk, False, code="net:disconnect")
            await self.sms.arefresh_from_db()
            self.assertEqual(self.sms.forward_attempts, attempt)
        self.assertEqual(self.sms.status, Message.FAILED)
        self.assertEqual(await smpp_server.due_for(self.user.pk, []), [])

    async def test_disconnect_releases_once_to_two_waiting_binds(self):
        from sms.models import Message
        a, b, c = [Session(SmppServer(), None, FakeWriter()) for _ in range(3)]
        for session in (a, b, c):
            session.user, session.mode = self.user, smpp_server.BIND_TRX
        await a.deliver_pending()
        self.assertEqual(len(a.writer.sent), 1)
        with mock.patch.object(smpp_server, "session_closed", mock.AsyncMock()):
            await a.close()
        await b.deliver_pending()
        await c.deliver_pending()
        self.assertEqual((len(b.writer.sent), len(c.writer.sent)), (1, 0))
        await b.handle(DELIVER_SM | RESP, ROK, next(iter(b.inflight)), b"")
        await self.sms.arefresh_from_db()
        self.assertEqual((self.sms.status, self.sms.forward_attempts), (Message.FORWARDED, 2))

    async def test_second_bind_waits_for_abandoned_claim_then_retries_once(self):
        from sms.models import Message
        a, b = [Session(SmppServer(), None, FakeWriter()) for _ in range(2)]
        for session in (a, b):
            session.user, session.mode = self.user, smpp_server.BIND_TRX
        await a.deliver_pending()
        await b.deliver_pending()
        self.assertEqual((len(a.writer.sent), len(b.writer.sent)), (1, 0))
        # Simulate a lost worker: no clean disconnect callback or response.
        a.writer.close()
        await Message.objects.filter(pk=self.sms.pk).aupdate(last_attempt_at=timezone.now() - timedelta(minutes=5))
        await b.deliver_pending()
        self.assertEqual(len(b.writer.sent), 1)
        await b.handle(DELIVER_SM | RESP, ROK, next(iter(b.inflight)), b"")
        await self.sms.arefresh_from_db()
        self.assertEqual(self.sms.status, Message.FORWARDED)
        self.assertEqual(self.sms.forward_attempts, 2)


class UnwrittenReceiptTests(PortalMixin, TestCase):
    def setUp(self):
        super().setUp()
        from tests.test_wholesale import fields
        world(self)
        self.ids = [engine.accept(self.cust_acc, fields()).message.pk for _ in range(2)]
        M.objects.filter(pk__in=self.ids).update(status=M.DELIVERED, stat="DELIVRD", err="000",
                                                done_at=timezone.now(), dlr_state=M.DLR_PENDING)

    async def test_close_while_claim_is_returning_writes_nothing(self):
        from asgiref.sync import sync_to_async
        session = Session(SmppServer(), None, FakeWriter())
        session.user = SmppUser(account=self.cust_acc, role=SmppUser.WHOLESALE)
        session.mode = smpp_server.BIND_TRX
        claim = smpp_server.wholesale_dlrs

        async def claim_then_close(*args, **kwargs):
            rows = await claim(*args, **kwargs)
            self.assertEqual(len(rows), 2)
            await session.close()
            return rows

        with mock.patch.object(smpp_server, "wholesale_dlrs", claim_then_close), \
                mock.patch.object(smpp_server, "session_closed", mock.AsyncMock()):
            await session.deliver_pending()
        self.assertEqual(session.writer.sent, [])
        again = await sync_to_async(engine.due_dlrs)(self.cust_acc.pk)
        self.assertCountEqual([m.pk for m in again], self.ids)
        self.assertTrue(all(m.dlr_attempts == 2 for m in again))

    async def test_close_during_first_write_releases_rest_of_batch(self):
        from asgiref.sync import sync_to_async
        session = Session(SmppServer(), None, FakeWriter())
        session.user = SmppUser(account=self.cust_acc, role=SmppUser.WHOLESALE)
        session.mode = smpp_server.BIND_TRX

        async def close_on_write(data):
            session.writer.write(data)
            await session.close()

        with mock.patch.object(session, "send", close_on_write), \
                mock.patch.object(smpp_server, "session_closed", mock.AsyncMock()):
            await session.deliver_pending()
        self.assertEqual(len(session.writer.sent), 1)
        again = await sync_to_async(engine.due_dlrs)(self.cust_acc.pk)
        self.assertCountEqual([m.pk for m in again], self.ids)
