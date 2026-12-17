"""Failures that used to stop everything after them (found in the Dec 2026 back-end crawl after Febo).

* retry waits checked after reading the oldest N rows: N waiting failures hid every newer SMS;
* one message the wholesale router couldn't plan stopped the whole queue;
* Jasmin's raw UCS-2 `content` was used instead of its hex `binary`;
* one account's error stopped every other account's invoices; one alert step stopped the others.
"""
import asyncio
from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest import mock

from django.conf import settings
from django.core.management import call_command
from django.test import SimpleTestCase, TestCase, TransactionTestCase
from django.utils import timezone

from crm.models import ClientSmsc, HttpEndpoint
from sms.models import Message
from tests.base import PortalMixin
from tests.test_client_push import world
from wholesale import router as wr


class WaitingFailuresDontHideNewSms(PortalMixin, TestCase):
    def setUp(self):
        world(self)

    def make(self, n, failed, **where):
        now = timezone.now()
        newer = timedelta(minutes=0 if failed else 30)  # the new SMS arrived after the failures
        for i in range(n):
            Message.objects.create(
                received_at=now - timedelta(hours=1) + newer + timedelta(seconds=i), source="447700900001",
                destination="447378195842", body=f"m{i}", client=self.cust, supplier=self.sup,
                status=Message.FAILED if failed else Message.RECEIVED,
                forward_attempts=1 if failed else 0, last_attempt_at=now if failed else None, **where)

    def test_client_bind_to_us(self):
        from sms import smpp_server
        login = self.their_login
        self.make(60, True, client_bind=login)  # more than the 50 read each time, all still waiting
        self.make(1, False, client_bind=login)
        got = smpp_server.due_for.func(login.pk, [])
        self.assertEqual([body for *_, body in got], ["m0"])

    def test_bind_we_make_to_the_client(self):
        from sms import client_push
        smsc = ClientSmsc.objects.create(account=self.cust, title="theirs", host="127.0.0.1", port=1,
                                         username="u", password="p")
        self.make(15, True, client_smsc=smsc)
        self.make(1, False, client_smsc=smsc)
        got = client_push.due_for.func(smsc.pk, [], 10)
        self.assertEqual(len(got), 1)

    def test_http_forwarding(self):
        from sms.management.commands.forward_pending import Command
        ep = HttpEndpoint.objects.create(account=self.cust, title="h", url="http://client.test/sms")
        self.make(201, True, http_endpoint=ep)
        self.make(1, False, http_endpoint=ep)
        with mock.patch("sms.management.commands.forward_pending.forward") as fwd:
            Command().run_once()
        self.assertEqual(fwd.call_count, 1)
        self.assertEqual(fwd.call_args[0][0].status, Message.RECEIVED)

    def test_failed_sms_past_its_wait_is_retried(self):
        from sms import smpp_server
        self.make(1, True, client_bind=self.their_login)
        Message.objects.update(last_attempt_at=timezone.now() - timedelta(minutes=3))  # wait for 1 attempt: 2 min
        self.assertEqual(len(smpp_server.due_for.func(self.their_login.pk, [])), 1)

    def test_one_bad_sms_does_not_stop_forwarding_or_receipts(self):
        from sms.management.commands.forward_pending import Command
        ep = HttpEndpoint.objects.create(account=self.cust, title="h", url="http://client.test/sms")
        self.make(2, False, http_endpoint=ep)
        calls = []

        def forward(m):
            calls.append(m.body)
            if m.body == "m0":
                raise RuntimeError("boom")
        with mock.patch("sms.management.commands.forward_pending.forward", forward), \
                mock.patch("wholesale.engine.push_http_dlrs", side_effect=RuntimeError("x")) as dlrs, \
                mock.patch("crm.notify.push_notifications", return_value=0) as notes:
            Command().run_once()
        self.assertEqual(calls, ["m0", "m1"])
        self.assertTrue(dlrs.called and notes.called)
        self.assertEqual(Message.objects.get(body="m0").status, Message.FAILED)


class DeadClientUrlDoesntStallOthers(PortalMixin, TestCase):
    def test_after_one_network_failure_that_clients_other_sms_wait_for_the_next_pass(self):
        from sms.management.commands.forward_pending import Command
        world(self)
        from crm.models import Account
        other = Account.objects.create(title="Other", is_client=True)
        dead = HttpEndpoint.objects.create(account=self.cust, title="dead", url="http://dead.test/sms")
        good = HttpEndpoint.objects.create(account=other, title="good", url="http://good.test/sms")
        now = timezone.now()
        for i in range(30):
            Message.objects.create(received_at=now - timedelta(minutes=10) + timedelta(seconds=i), source="1",
                                   destination="447378195842", body=f"d{i}", client=self.cust, http_endpoint=dead,
                                   status=Message.RECEIVED)
        Message.objects.create(received_at=now, source="1", destination="447378195891", body="g", client=other,
                               http_endpoint=good, status=Message.RECEIVED)
        tried = []

        def forward(m):
            tried.append(m.body)
            if m.http_endpoint_id == dead.pk:
                m.client_code = "net:timeout"  # in real life this took FORWARD_TIMEOUT (10 s)
                return False
            return True
        with mock.patch("sms.management.commands.forward_pending.forward", forward):
            Command().run_once()
        self.assertEqual(tried, ["d0", "g"])


class BusyClientUrlDoesntHideOthers(PortalMixin, TestCase):
    def test_a_backlog_for_one_url_doesnt_keep_others_out_of_the_pass(self):
        from sms.management.commands.forward_pending import Command
        world(self)
        from crm.models import Account
        other = Account.objects.create(title="Other", is_client=True)
        busy = HttpEndpoint.objects.create(account=self.cust, title="busy", url="http://busy.test/sms")
        good = HttpEndpoint.objects.create(account=other, title="good", url="http://good.test/sms")
        now = timezone.now()
        Message.objects.bulk_create([Message(received_at=now - timedelta(minutes=10) + timedelta(seconds=i), source="1",
                                             destination="447378195842", body=f"b{i}", client=self.cust,
                                             http_endpoint=busy, status=Message.RECEIVED) for i in range(250)])
        Message.objects.create(received_at=now, source="1", destination="447378195891", body="g", client=other,
                               http_endpoint=good, status=Message.RECEIVED)
        tried = []

        def forward(m):
            tried.append(m.body)
            return True
        with mock.patch("sms.management.commands.forward_pending.forward", forward):
            Command().run_once()
        self.assertIn("g", tried)  # used to wait until all 250 of the other Client's SMS were through
        self.assertEqual(len(tried), 26)


class WaitingReceiptsDontHideNewOnes(TestCase):
    def test_backoff_query(self):
        from core.backoff import ready
        from django.db.models import Q
        now = timezone.now()
        q = ready(failed=Q(status="failed"), attempts="forward_attempts", last="last_attempt_at",
                  step=timedelta(minutes=1), max_attempts=5, now=now)
        sql = str(Message.objects.filter(q).query)
        self.assertIn("forward_attempts", sql)


class OneBadWholesaleMessage(SimpleTestCase):
    def test_router_skips_it_and_sends_the_rest(self):
        r = wr.Router()
        link = SimpleNamespace(bind=SimpleNamespace(account_id=1), can_send=True, has_capacity=lambda: True)
        r.links = {0: link}
        now = timezone.now()
        bad, good = SimpleNamespace(pk=1, message_id="bad", created_at=now), SimpleNamespace(
            pk=2, message_id="good", created_at=now)
        sent, refused = [], []

        def plan(m, customers, shared):  # how the router plans each message of a batch
            if m.pk == 1:
                raise LookupError("customer settings gone")
            return [SimpleNamespace(vendor_id=1)]

        async def send(link, m, c):
            sent.append(m.pk)

        async def give_up(pk, why):
            refused.append(pk)

        async def go():
            with mock.patch.object(wr, "due_messages", mock.AsyncMock(return_value=[bad, good])), \
                    mock.patch.object(wr, "_plan_one", plan), mock.patch.object(wr, "give_up", give_up), \
                    mock.patch.object(r, "send", send):
                await r.dispatch_once()
                await asyncio.sleep(0)
        asyncio.run(go())
        self.assertEqual((sent, refused), ([2], [1]))


class JasminUnicode(PortalMixin, TestCase):
    def test_ucs2_from_a_bind_we_make_is_read_from_binary(self):
        world(self)
        from crm.models import Smsc
        smsc = Smsc.objects.create(account=self.sup, title="Febo", ip="10.0.0.9", username="u", password="p")
        text = "مرحبا 你好"
        raw = text.encode("utf-16-be")
        r = self.client.post(f"/ingest/jasmin/?token={settings.INGEST_TOKEN}", {
            "from": "447700900123", "to": "447378195842", "origin-connector": smsc.connector_id,
            "content": raw.decode("latin-1"), "binary": raw.hex(), "coding": "8"})
        self.assertEqual(r.content, b"ACK/Jasmin")
        self.assertEqual(Message.objects.get().body, text)


    def test_jasmin_sends_coding_as_a_raw_byte(self):
        """Jasmin 0.11 posts coding as the data_coding byte itself ("\x08"), not "8". Read as digits it failed,
        the raw content with NUL bytes went to the database, we answered 500 and Jasmin dropped the SMS."""
        world(self)
        from crm.models import Smsc
        smsc = Smsc.objects.create(account=self.sup, title="Febo", ip="10.0.0.9", username="u", password="p")
        for text, raw, coding in (("مرحبا 你好", "مرحبا 你好".encode("utf-16-be"), "\x08"),
                                  ("mail me @ home", b"mail me \x00 home", "\x00")):
            r = self.client.post(f"/ingest/jasmin/?token={settings.INGEST_TOKEN}", {
                "from": "447700900123", "to": "447378195842", "origin-connector": smsc.connector_id,
                "content": raw.decode("latin-1"), "binary": raw.hex(), "coding": coding})
            self.assertEqual(r.content, b"ACK/Jasmin")
            self.assertEqual(Message.objects.order_by("-pk").first().body, text)


class OneAccountDoesntStopInvoices(PortalMixin, TestCase):
    def test_other_accounts_still_run(self):
        from crm.management.commands.send_statements import Command
        world(self)
        for a in (self.sup, self.cust):
            a.auto_statements, a.billing_email = True, "x@example.com"
            a.save()
        seen = []

        def send_for(acc, o, scheduled):
            seen.append(acc.pk)
            if acc.pk == self.sup.pk:
                raise RuntimeError("bad data")
            return 1, 0, 0
        cmd = Command()
        with mock.patch.object(cmd, "send_for", send_for):
            cmd.run_once({"verbosity": 0}, scheduled=True)
        self.assertEqual(sorted(seen), sorted([self.sup.pk, self.cust.pk]))


class OneAlertStepDoesntStopTheOthers(SimpleTestCase):
    def test_traffic_failure_still_checks_binds(self):
        from monitor.management.commands import check_alerts
        with mock.patch.object(check_alerts.engine, "run", return_value=[]) as run, \
                mock.patch.object(check_alerts.engine, "traffic", side_effect=RuntimeError("x")), \
                mock.patch.object(check_alerts, "prune") as prune, \
                mock.patch.object(check_alerts.service, "beat"):
            with self.assertRaises(RuntimeError):
                call_command("check_alerts")  # not looping: the error is raised, after the bind check ran
        self.assertTrue(run.called)
        self.assertFalse(prune.called)




class ReusedSupplierMessageIds(PortalMixin, TestCase):
    """Route Clients' platforms often count message ids from 1 again after a restart."""

    def test_receipt_goes_to_the_waiting_message_not_an_old_finished_one(self):
        from tests.test_wholesale import fields, world as ws_world
        from wholesale import engine
        from wholesale.models import OutboundMessage as M
        ws_world(self)
        old = engine.accept(self.cust_acc, fields()).message
        engine.vendor_accepted(old.pk, self.v1.pk, self.b1.pk, "1", Decimal("0.01"))
        M.objects.filter(pk=old.pk).update(status=M.DELIVERED, stat="DELIVRD",
                                           created_at=timezone.now() - timedelta(hours=2))
        new = engine.accept(self.cust_acc, fields()).message
        engine.vendor_accepted(new.pk, self.v1.pk, self.b1.pk, "1", Decimal("0.01"))
        self.assertEqual(engine.find_by_vendor_id(self.v1.pk, "1").pk, new.pk)

    def test_receipt_before_our_id_is_saved_is_retried_not_swallowed(self):
        from tests.test_wholesale import fields, world as ws_world
        from wholesale import engine
        from wholesale.models import OutboundMessage as M
        ws_world(self)
        old = engine.accept(self.cust_acc, fields()).message
        engine.vendor_accepted(old.pk, self.v1.pk, self.b1.pk, "1", Decimal("0.01"))
        M.objects.filter(pk=old.pk).update(status=M.DELIVERED, created_at=timezone.now() - timedelta(hours=2))
        self.assertIsNone(engine.find_by_vendor_id(self.v1.pk, "1"))  # the router retries for ~30 s


class OneCustomerFloodDoesntHideOthers(PortalMixin, TestCase):
    """From the back-end bug hunt: the router read the oldest queued messages from everyone, so one customer's
    flood waiting for a busy Client kept every other customer's SMS out of each round until it expired."""

    def test_every_customer_gets_a_turn_in_the_queue(self):
        from crm.models import Account
        from tests.test_wholesale import fields, world as ws_world
        from wholesale import engine
        from wholesale.models import Customer, OutboundMessage as M, SellRate
        ws_world(self)
        for _ in range(30):  # a flood from one customer, all older than the other's message
            engine.accept(self.cust_acc, fields())
        other = Account.objects.create(title="Small customer")
        Customer.objects.create(account=other, balance=Decimal("10"))
        SellRate.objects.create(account=other, country=self.uk, rate=Decimal("0.030"))
        late = engine.accept(other, fields()).message
        self.assertEqual(M.objects.filter(status=M.QUEUED).count(), 31)
        due = wr._due_messages([], limit=10, per_customer=5)
        self.assertIn(late.pk, [m.pk for m in due])
        self.assertEqual(sum(1 for m in due if m.customer_id == self.cust_acc.pk), 5)


class NulBytesInText(PortalMixin, TestCase):
    def test_http_supplier_sms_with_a_nul_is_stored(self):
        world(self)
        from crm.models import HttpUser
        key = HttpUser.objects.create(account=self.sup, title="h").api_key
        r = self.client.post("/api/sms/inbound/", {"to": "447378195842", "from": "1", "message": "a\0b"},
                             HTTP_X_API_KEY=key)
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(Message.objects.get().body, "ab")

    def test_wholesale_sms_with_a_nul_is_stored(self):
        from tests.test_wholesale import fields, world as ws_world
        from wholesale import engine
        ws_world(self)
        r = engine.accept(self.cust_acc, fields(body="a\0b"))
        self.assertEqual((r.status, r.message.body), (engine.ROK, "ab"))


class TooManyConnectionsOnOneLogin(PortalMixin, TransactionTestCase):
    def test_extra_connections_are_refused_and_others_still_bind(self):
        from django.test import override_settings
        from crm.models import Account, SmppUser
        from sms.smpp_server import SmppServer
        from tests.base import stop_loop
        from tests.test_smpp_workers import bind, start
        acc = Account.objects.create(title="Sup", is_supplier=True)
        SmppUser.objects.create(account=acc, title="a", username="loopy", password="pw1")
        SmppUser.objects.create(account=acc, title="b", username="calm", password="pw2")
        srv = SmppServer("127.0.0.1", 0, poll=0.1)
        loop, t = start(srv)
        clients = []
        try:
            with override_settings(SMPP_MAX_SESSIONS=2):
                clients += [bind(srv.port, "loopy", "pw1"), bind(srv.port, "loopy", "pw1")]
                with self.assertRaises(Exception):
                    bind(srv.port, "loopy", "pw1")
                clients.append(bind(srv.port, "calm", "pw2"))  # another login is unaffected
        finally:
            for c in clients:
                c.disconnect()
            asyncio.run_coroutine_threadsafe(srv.stop(), loop).result(2)
            stop_loop(loop, t)



class SlowAiChatDoesntHoldUpOthers(SimpleTestCase):
    def test_other_chats_are_answered_while_one_is_slow(self):
        import threading
        from concurrent.futures import ThreadPoolExecutor
        from assistant.management.commands.run_assistant import Command
        release, answered = threading.Event(), []

        class Engine:
            @staticmethod
            def pending(limit=5):
                return [pk for pk in (1, 2) if pk not in answered][:limit]

            @staticmethod
            def answer(pk):
                if pk == 1:
                    release.wait(5)  # a chat that takes minutes (tool calls, slow API, retries)
                answered.append(pk)

        cmd = Command()
        cmd.busy, cmd.lock = set(), threading.Lock()
        pool = ThreadPoolExecutor(max_workers=4)
        with mock.patch("assistant.management.commands.run_assistant.connection"):
            self.assertEqual(cmd.answer_chats(Engine, pool), 2)
            for _ in range(50):
                if answered:
                    break
                __import__("time").sleep(0.05)
            self.assertEqual(answered, [2])  # used to wait behind chat 1
            self.assertEqual(cmd.answer_chats(Engine, pool), 0)  # chat 1 isn't started twice
            release.set()
            pool.shutdown(wait=True)
        self.assertEqual(sorted(answered), [1, 2])
        self.assertEqual(cmd.busy, set())
