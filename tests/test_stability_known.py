"""Known stability bugs, each pinned by a test that fails today (marked expectedFailure with its issue).

How this works with the board (AGENTS.md, "How to pick up work"): whoever fixes the issue removes the
@expectedFailure line in the same PR. If a fix lands without that, CI goes red with "unexpected success",
so a fixed bug can never quietly come back. Found by `manage.py soak_test` or by hand (docs/stability.md).
"""
import asyncio
import unittest
from unittest import mock

from django.db import OperationalError
from django.test import SimpleTestCase, TestCase, TransactionTestCase, override_settings
from django.utils import timezone

from tests.base import PortalMixin
from tests.test_wholesale import fields, world
from wholesale import engine
from wholesale.models import OutboundMessage as M

from sms.smpp_server import pdu
from wholesale import router as wr

DELIVER_SM, RESP = 0x05, 0x80000000
RECEIPT_TEXT = b"id:abc123 sub:001 dlvrd:001 submit date:2612180508 done date:2612180508 stat:DELIVRD err:000 text:"


def receipt_body():
    return (b"\0" + bytes([1, 1]) + b"447700100001\0" + bytes([5, 0]) + b"Soak\0"
            + bytes([0x04, 0, 0]) + b"\0\0" + bytes([0, 0, 0, 0, len(RECEIPT_TEXT)]) + RECEIPT_TEXT)


class FakeWriter:
    def __init__(self):
        self.sent = []

    def write(self, data):
        self.sent.append(data)

    async def drain(self):
        pass


class ReceiptDuringDatabaseRestart(SimpleTestCase):
    """Issue #120: a Client's receipt that arrives while the database is restarting is acknowledged and
    thrown away. The Supplier never gets it; the message sits as submitted until expiry."""

    def test_persistent_database_failure_requests_redelivery(self):
        async def run():
            link = wr.Link(router=None, bind=mock.Mock(pk=1, account_id=2, tps=100, window=10), mode=0x09)
            link.writer = FakeWriter()
            with mock.patch.object(wr, "store_receipt", mock.AsyncMock(side_effect=OperationalError())), \
                    mock.patch("asyncio.sleep", mock.AsyncMock()):
                await link.receipt_slots.acquire()
                await link.on_deliver(7, receipt_body())
            self.assertEqual(link.writer.sent, [pdu(DELIVER_SM | RESP, 0x08, 7, b"\0")])

        asyncio.run(run())

    def test_receipt_is_not_lost_when_the_database_is_briefly_down(self):
        bind = mock.Mock(pk=1, account_id=2, tps=100, window=10)
        calls = []

        async def store(vendor_id, bind_id, receipt):
            calls.append(receipt["id"])
            if len(calls) == 1:
                raise OperationalError("the database system is shutting down")
            return True

        async def run():
            link = wr.Link(router=None, bind=bind, mode=0x09)
            link.writer = FakeWriter()
            with mock.patch.object(wr, "store_receipt", store), \
                    mock.patch.object(wr, "unmatched", mock.AsyncMock()), \
                    mock.patch("asyncio.sleep", mock.AsyncMock()):
                await link.receipt_slots.acquire()
                await link.on_deliver(7, receipt_body())
                for _ in range(50):          # let any background retry run
                    await asyncio.sleep(0)
            return link.writer.sent

        sent = asyncio.run(run())
        resp = [d for d in sent if int.from_bytes(d[4:8], "big") == DELIVER_SM | RESP]
        self.assertEqual(len(resp), 1)
        status = int.from_bytes(resp[0][8:12], "big")
        self.assertEqual(status, 0)
        self.assertEqual(calls, ["abc123", "abc123"])
        # Either way is fine: refuse it for now (non-zero status, so the Client sends it again), or keep it and
        # store it once the database is back. Acknowledging it with 0 and never storing it loses it.
        self.assertTrue(status != 0 or calls.count("abc123") >= 2,
                        f"receipt acknowledged with status {status} and stored {len(calls) - 1} time(s) after the error")


class ReceiptAfterReconnect(PortalMixin, TestCase):
    """Issue #122: a receipt that was on its way to a Supplier when it reconnected (a normal, deliberate
    reconnect) is treated as a failed delivery and waits out the retry back-off (30 s and up) instead of going
    out on the new bind straight away. Found by soak_test (reconnect-receipts:Stream)."""

    def setUp(self):
        world(self)

    def test_receipt_in_flight_at_disconnect_goes_out_on_the_next_bind_at_once(self):
        m = engine.accept(self.cust_acc, fields()).message
        M.objects.filter(pk=m.pk).update(status=M.DELIVERED, stat="DELIVRD", err="000",
                                         done_at=timezone.now(), dlr_state=M.DLR_PENDING)
        first = engine.due_dlrs(self.cust_acc.pk)
        self.assertEqual([x.pk for x in first], [m.pk])
        # Session.close() for a connection that dropped with this receipt still waiting for its answer:
        engine.dlr_result(m.pk, False, "Customer disconnected before confirming", "net:disconnect")
        m.refresh_from_db()
        self.assertEqual((m.dlr_state, m.dlr_attempts), (M.DLR_PENDING, 1))
        again = engine.due_dlrs(self.cust_acc.pk)
        self.assertEqual([x.pk for x in again], [m.pk], "the receipt waits for the retry back-off after a "
                                                         "disconnect, instead of going out on the new bind")

        self.assertEqual(again[0].dlr_attempts, 2)
        self.assertEqual(engine.due_dlrs(self.cust_acc.pk), [])
        engine.dlr_result(m.pk, False, "refused", "smpp:0x08")
        self.assertEqual(engine.due_dlrs(self.cust_acc.pk), [])
        m.refresh_from_db()
        self.assertEqual(m.dlr_state, M.DLR_FAILED)

    def test_repeated_disconnects_exhaust_receipt_attempts(self):
        from django.conf import settings
        m = engine.accept(self.cust_acc, fields()).message
        M.objects.filter(pk=m.pk).update(status=M.DELIVERED, stat="DELIVRD", err="000",
                                         done_at=timezone.now(), dlr_state=M.DLR_PENDING)
        for attempt in range(1, settings.WHOLESALE_DLR_MAX_ATTEMPTS + 1):
            self.assertEqual([x.pk for x in engine.due_dlrs(self.cust_acc.pk)], [m.pk])
            engine.dlr_result(m.pk, False, code="net:disconnect")
            m.refresh_from_db()
            self.assertEqual(m.dlr_attempts, attempt)
        self.assertEqual(m.dlr_state, M.DLR_FAILED)
        self.assertEqual(engine.due_dlrs(self.cust_acc.pk), [])

    def test_reply_requeues_once_on_disconnect(self):
        from wholesale.models import Reply
        r = Reply.objects.create(customer=self.cust_acc, received_at=timezone.now(),
                                 source="447700900001", destination="Example", payload=b"test")
        self.assertEqual(engine.due_replies(self.cust_acc.pk), [r])
        engine.reply_result(r.pk, False, code="net:disconnect")
        self.assertEqual(engine.due_replies(self.cust_acc.pk), [r])
        self.assertEqual(engine.due_replies(self.cust_acc.pk), [])
        engine.reply_result(r.pk, True)
        engine.reply_result(r.pk, False, code="net:disconnect")
        r.refresh_from_db()
        self.assertEqual((r.state, r.attempts), (Reply.SENT, 2))


class FirstQueryAfterDatabaseRestart(PortalMixin, TransactionTestCase):
    """Issue #123: after PostgreSQL restarts, a background service's idle database connection is dead but
    still kept (CONN_MAX_AGE 600). dbhealth.heal() only drops connections that already had an error or are
    old, and the SMPP helpers' _retry() retries on the same dead connection, so the next query fails. Found by
    soak_test: the first Supplier to bind to an idle SMPP server after a restart had its connection dropped
    with no answer ("SMPP session error ... terminating connection due to administrator command")."""

    def test_bind_works_after_the_database_dropped_the_idle_connection(self):
        from asgiref.sync import sync_to_async
        from django.db import connection
        from core.dbhealth import aheal
        from crm.models import Account, SmppUser
        from sms.smpp_server import ROK, authenticate
        acc = Account.objects.create(title="Supplier X")
        SmppUser.objects.create(account=acc, username="supx", password="pw", role=SmppUser.WHOLESALE, enabled=True)

        @sync_to_async
        def backend_pid():
            with connection.cursor() as c:
                c.execute("select pg_backend_pid()")
                return c.fetchone()[0]

        async def before():
            self.assertEqual((await authenticate("supx", "pw", "192.0.2.1"))[1], ROK)
            return await backend_pid()

        async def after():
            await aheal()                     # what every service loop does once a second
            try:
                return (await authenticate("supx", "pw", "192.0.2.1"))[1]
            except OperationalError as e:
                return e
            finally:
                await sync_to_async(lambda: connection.close())()   # in that thread, or the test DB stays in use

        pid = asyncio.run(before())          # the service's connection, opened and now idle
        with connection.cursor() as c:       # the "restart": the server ends that connection
            c.execute("select pg_terminate_backend(%s)", [pid])
        self.assertEqual(asyncio.run(after()), ROK)


class LongSmsOverHttpIsAllOrNothing(PortalMixin, TestCase):
    """Issue #130: a long SMS sent to /api/wholesale/send/ is accepted part by part. If a later part is refused
    (prepaid credit runs out, a cap is reached), the earlier parts are already queued and charged and go out
    to the Client, while the Supplier gets an error and normally resends the whole message: the handset
    gets half a message, then the whole message again, and the Supplier pays for the first half twice."""

    def setUp(self):
        from wholesale.models import ApiKey, Customer
        world(self, balance="0.04")   # one 0.03 part fits, the second doesn't
        Customer.objects.filter(pk=self.cust.pk).update(credit_mode=Customer.CREDIT_PREPAID)
        self.key = ApiKey.objects.create(account=self.cust_acc, title="live")

    def test_refused_second_part_leaves_nothing_queued_or_charged(self):
        from decimal import Decimal
        from crm.models import Notification, NotificationEvent
        hook = Notification.objects.create(account=self.cust_acc, url="https://example.invalid/limits")
        self.cust.refresh_from_db()
        before = self.cust.balance
        self.assertEqual(before, Decimal("0.040"))
        ledger_before = list(self.cust.ledger.values_list("pk", "amount"))
        r = self.client.post("/api/wholesale/send/", {"to": "447700900123", "from": "MyBank", "text": "x" * 200},
                             HTTP_X_API_KEY=self.key.key)
        self.assertNotEqual(r.status_code, 200)
        self.assertEqual(r.status_code, 402)
        self.assertEqual(r.json()["ids"], [])
        self.assertEqual(M.objects.filter(status=M.REFUSED).count(), 1)
        self.assertEqual(engine.usage(self.cust_acc, timezone.now()), (0, 0))
        self.assertFalse(M.objects.filter(status=M.QUEUED).exists(), "part 1 of a refused long SMS is still queued")
        self.cust.refresh_from_db()
        # PostgreSQL returns Customer.balance at its declared five-place scale.
        self.assertEqual(str(self.cust.balance), "0.04000", "part 1 of a refused long SMS was charged")
        self.assertEqual(self.cust.balance.as_tuple(), before.as_tuple())
        self.assertEqual(list(self.cust.ledger.values_list("pk", "amount")), ledger_before)
        self.assertEqual(list(hook.events.values_list("event", "key")), [(NotificationEvent.LIMIT, "credit")])
        self.assertEqual(M.objects.get(status=M.REFUSED).charged, Decimal("0"))

    def test_daily_cap_rolls_back_first_part(self):
        self.cust.balance = "1.00"
        self.cust.daily_limit = 1
        self.cust.save(update_fields=["balance", "daily_limit"])
        response = self.client.post("/api/wholesale/send/", {"to": "447700900123", "from": "MyBank",
                                                             "text": "x" * 200}, HTTP_X_API_KEY=self.key.key)
        self.assertNotEqual(response.status_code, 200)
        self.assertEqual(response.json()["ids"], [])
        self.assertFalse(M.objects.filter(status=M.QUEUED).exists())
        self.assertEqual(engine.usage(self.cust_acc, timezone.now()), (0, 0))

    def test_success_keeps_both_parts(self):
        from decimal import Decimal
        self.cust.balance = Decimal("1")
        self.cust.save(update_fields=["balance"])
        response = self.client.post("/api/wholesale/send/", {"to": "447700900123", "from": "MyBank",
                                                             "text": "x" * 200}, HTTP_X_API_KEY=self.key.key)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(set(response.json()["ids"])), 2)
        self.assertEqual(M.objects.filter(status=M.QUEUED).count(), 2)
        self.assertEqual(engine.usage(self.cust_acc, timezone.now()), (2, Decimal("0.060")))
        self.cust.refresh_from_db()
        self.assertEqual(self.cust.balance, Decimal("0.940"))


class HttpThrottleCountsEveryPart(PortalMixin, TestCase):
    """Issue #134: the HTTP send API takes one token per request, however many parts the text splits into,
    while the SMPP side counts every submit_sm. A key set to 2 messages per second can push two 3-part
    messages (6 parts) in the same second, so long texts bypass the limit the Client route was sized for.

    Burst rule (decided in review): the bucket holds `tps` tokens and each part costs one. A message with
    more parts than the bucket holds is still accepted when the bucket is full (tokens go below zero), so a
    long text can never be stuck forever; the key then waits until the debt is paid back. The clock is
    frozen so nothing refills between calls on a slow CI runner."""

    def setUp(self):
        from wholesale import api
        from wholesale.models import ApiKey
        world(self, balance="100")
        self.key = ApiKey.objects.create(account=self.cust_acc, title="live", tps=2)
        api._buckets.pop(self.key.pk, None)
        self.addCleanup(api._buckets.pop, self.key.pk, None)
        clock = mock.patch("wholesale.api.time.monotonic", return_value=1000.0)
        clock.start()
        self.addCleanup(clock.stop)

    def send(self, chars):
        return self.client.post("/api/wholesale/send/", {"to": "447700900123", "from": "MyBank", "text": "x" * chars},
                                HTTP_X_API_KEY=self.key.key)

    def test_first_long_sms_into_a_full_bucket_is_accepted(self):
        # Guard against rejecting every request larger than the bucket.
        self.assertEqual(self.send(400).status_code, 200, "a 3-part SMS into a full 2-token bucket was refused")

    def test_second_long_sms_in_the_same_second_is_throttled(self):
        self.assertEqual(self.send(400).status_code, 200)   # 3 parts: bucket goes below zero
        self.assertEqual(self.send(400).status_code, 429, "a second 3-part SMS in the same second was let through")

    def test_two_part_sms_uses_the_whole_bucket(self):
        self.assertEqual(self.send(200).status_code, 200)   # 2 parts = exactly the 2 tokens
        self.assertEqual(self.send(200).status_code, 429, "a 2-part SMS left tokens over for another one")


    def test_rejection_does_not_consume_remaining_token(self):
        self.assertEqual(self.send(10).status_code, 200)
        self.assertEqual(self.send(200).status_code, 429)
        self.assertEqual(M.objects.filter(status=M.QUEUED).count(), 1)
        self.assertEqual(self.send(10).status_code, 200)

    def test_oversized_message_must_repay_debt_before_next_part(self):
        from wholesale import api
        self.assertEqual(self.send(400).status_code, 200)
        api.time.monotonic.return_value = 1000.5
        self.assertEqual(self.send(10).status_code, 429)
        api.time.monotonic.return_value = 1001.0
        self.assertEqual(self.send(10).status_code, 200)

    def test_threads_share_one_worker_bucket(self):
        from concurrent.futures import ThreadPoolExecutor
        from wholesale import api
        with ThreadPoolExecutor(max_workers=4) as pool:
            refused = list(pool.map(lambda _: api._throttled(self.key, 2), range(16)))
        self.assertEqual(refused.count(False), 1)


class SmppConnectionRetry(SimpleTestCase):
    def test_close_before_retry_outside_transaction(self):
        from sms.smpp_server import _retry
        with mock.patch("django.db.connection") as db, mock.patch("time.sleep"):
            db.in_atomic_block = False

            @_retry
            def query():
                if not db.close.called:
                    raise OperationalError("disconnected")
                return "connected"

            self.assertEqual(query(), "connected")
            db.close.assert_called_once_with()

    def test_failure_propagates_inside_transaction(self):
        from sms.smpp_server import _retry
        with mock.patch("django.db.connection") as db, mock.patch("time.sleep"):
            db.in_atomic_block = True
            query = mock.Mock(side_effect=OperationalError("disconnected"))
            with self.assertRaises(OperationalError):
                _retry(query)()
            db.close.assert_not_called()
            query.assert_called_once_with()


class OverlongSenderIsRefused(PortalMixin, TestCase):
    """Issue #143: a sender (source) longer than SMPP allows (20 characters) is accepted and charged, then
    silently cut to 20 when the submit_sm is built for the Client (wholesale/pdu.py). The handset sees a
    different sender from the one the customer asked for, and nobody is told."""

    def setUp(self):
        from wholesale.models import ApiKey
        from wholesale import api
        world(self, balance="100")
        self.key = ApiKey.objects.create(account=self.cust_acc, title="live", tps=100)
        api._buckets.clear()  # other tests leave buckets behind (one froze the clock)

    def test_21_character_sender_is_refused_not_cut(self):
        r = self.client.post("/api/wholesale/send/", {"to": "447700900123", "from": "B" * 21, "text": "hi"},
                             HTTP_X_API_KEY=self.key.key)
        self.assertEqual(r.status_code, 400, "a sender too long for SMPP was accepted")
        self.assertFalse(M.objects.filter(status=M.QUEUED).exists())

        self.assertEqual(r.json()["ids"], [])
        self.assertEqual(M.objects.get(status=M.REFUSED).answer_code, "smpp:0x0A")
        self.cust.refresh_from_db()
        self.assertEqual(self.cust.balance, 100)
        self.assertEqual(engine.usage(self.cust_acc, timezone.now()), (0, 0))

    def test_long_sender_is_refused_by_the_shared_acceptance_path(self):
        result = engine.accept(self.cust_acc, fields(src="B" * 80))
        self.assertEqual(result.status, 0x0A)
        self.assertEqual(result.message.status, M.REFUSED)
        self.assertEqual(result.message.charged, 0)

    def test_20_character_sender_still_goes(self):
        # Guard: the longest sender SMPP allows must keep working.
        r = self.client.post("/api/wholesale/send/", {"to": "447700900123", "from": "B" * 20, "text": "hi"},
                             HTTP_X_API_KEY=self.key.key)
        self.assertEqual(r.status_code, 200)


class OverlongHttpTextIsRefused(PortalMixin, TestCase):
    """Issue #158: over the HTTP API, a text needing more than 255 parts crashes the request with a server
    error (500). The long-SMS header holds the part count in one byte, so wholesale/api.py split() raises
    ValueError. The customer gets no clear answer and may retry the same oversized text forever."""

    def setUp(self):
        from wholesale.models import ApiKey
        from wholesale import api
        world(self, balance="100")
        self.key = ApiKey.objects.create(account=self.cust_acc, title="live", tps=1000)
        api._buckets.clear()

    def test_text_over_255_parts_gets_a_clear_refusal(self):
        self.client.raise_request_exception = False
        r = self.client.post("/api/wholesale/send/", {"to": "447700900123", "from": "Soak", "text": "a" * (153 * 256)},
                             HTTP_X_API_KEY=self.key.key)
        self.assertEqual(r.status_code, 400, "an oversized text crashed the request instead of being refused")
        self.assertIn("error", r.json())
        self.assertFalse(M.objects.exclude(status=M.REFUSED).exists())
        self.cust.refresh_from_db()
        self.assertEqual(self.cust.balance, 100)

    def test_encoded_overflow_is_refused_before_throttling(self):
        # Extension characters need two septets and emoji need two UTF-16 units.
        with mock.patch("wholesale.api._throttled") as throttle:
            for char, per_part in (("^", 76), ("界", 67), ("😀", 33)):
                with self.subTest(char=char):
                    response = self.client.post("/api/wholesale/send/", {
                        "to": "447700900123", "from": "Soak", "text": char * (per_part * 255 + 1),
                    }, HTTP_X_API_KEY=self.key.key)
                    self.assertEqual(response.status_code, 400)
                    self.assertIn("255", response.json()["error"])
            throttle.assert_not_called()
        self.assertFalse(M.objects.exists())

    def test_255_part_split_still_works(self):
        # Guard: the largest text the header can describe must still split cleanly.
        from wholesale.api import split
        parts = split("a" * (153 * 255))
        self.assertEqual(len(parts), 255)
        self.assertEqual(parts[-1][3][1:], (255, 255))


class UnsendableSenderIsRefused(PortalMixin, TestCase):
    """Issue #160: a sender with characters SMPP can't carry is accepted and charged, then wholesale/pdu.py
    encodes it as latin-1 with "replace", so the Client gets '?' in place of what the customer paid for."""

    def setUp(self):
        from wholesale.models import ApiKey
        from wholesale import api
        world(self, balance="100")
        self.key = ApiKey.objects.create(account=self.cust_acc, title="live", tps=1000)
        api._buckets.clear()

    def test_sender_smpp_cannot_carry_is_refused(self):
        result = engine.accept(self.cust_acc, fields(src="Shop\u20ac\U0001F600"))
        self.assertEqual(result.status, 0x0A, "a sender SMPP can't carry was accepted")
        self.assertEqual(result.message.charged, 0)

    def test_http_refuses_unencodable_sender_without_charging(self):
        response = self.client.post("/api/wholesale/send/",
                                    {"to": "447700900123", "from": "Ä€😀", "text": "hi"},
                                    HTTP_X_API_KEY=self.key.key)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["error"], "Sender ID has characters SMPP can't carry")
        self.assertEqual(response.json()["ids"], [])
        refused = M.objects.get()
        self.assertEqual((refused.status, refused.answer_code, refused.charged), (M.REFUSED, "smpp:0x0A", 0))

    def test_plain_senders_still_go(self):
        # Guard: ordinary alphanumeric and numeric senders keep working.
        for src in ("Example", "+447700900123", "Café"):
            r = self.client.post("/api/wholesale/send/", {"to": "447700900123", "from": src, "text": "hi"},
                                 HTTP_X_API_KEY=self.key.key)
            self.assertEqual(r.status_code, 200, src)


class BrokenUnicodeTextIsRefused(PortalMixin, TestCase):
    """Issue #161: a JSON text holding a lone surrogate escape ("\\ud800") crashes HTTP send with a 500."""

    def setUp(self):
        from wholesale.models import ApiKey
        from wholesale import api
        world(self, balance="100")
        self.key = ApiKey.objects.create(account=self.cust_acc, title="live", tps=1000)
        api._buckets.clear()

    def post(self, raw_text):
        body = '{"to": "447700900123", "from": "Soak", "text": "%s"}' % raw_text
        return self.client.post("/api/wholesale/send/", body, content_type="application/json",
                                HTTP_X_API_KEY=self.key.key)

    def test_lone_surrogate_gets_a_clear_refusal(self):
        self.client.raise_request_exception = False
        r = self.post("\\ud800")
        self.assertEqual(r.status_code, 400, "broken unicode crashed the request")
        self.assertFalse(M.objects.exclude(status=M.REFUSED).exists())
        self.cust.refresh_from_db()
        self.assertEqual(self.cust.balance, 100)

    def test_broken_text_is_rejected_before_queueing_any_part(self):
        before = M.objects.count()
        for text in ("\\udfff", "a" * 170 + "\\ud800x", "\\ud800\\ud800"):
            with self.subTest(text=text):
                response = self.post(text)
                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.json()["error"], "text has characters that can't be sent")
                self.assertEqual(M.objects.count(), before)
                self.cust.refresh_from_db()
                self.assertEqual(self.cust.balance, 100)

    def test_real_emoji_still_goes(self):
        # Guard: a valid surrogate pair (an emoji) is normal text.
        self.assertEqual(self.post("hi \\ud83d\\ude00").status_code, 200)


class VoiceNeverCrossesPortals(PortalMixin, TestCase):
    """Issue #164: a call from a Supplier's origination IP in portal A, to a number held in portal B, is taken
    by portal B (connected to B's Client, billed to B's Supplier) whenever B's Supplier has no origination IPs
    listed. voice/routing.py identify() finds numbers platform-wide and the only check is the number's own
    Supplier IPs. SMS already refuses this ("another portal's number: never route across portals")."""

    def setUp(self):
        from decimal import Decimal
        from django.core.management import call_command
        from core.models import Country, Currency, PaymentTerms
        from core.tenancy import use_tenant
        from crm.models import Account, OriginationIp, TerminationIp
        from inventory import services
        from inventory.models import BillingGroup, BillingGroupRate, Number
        from tests.base import make_portal
        call_command("seed_lookups", verbosity=0)
        uk, gbp = Country.objects.get(name="United Kingdom"), Currency.objects.get(code="GBP")
        terms = PaymentTerms.objects.get(title="30/45")
        # Portal A (current): a Supplier whose calls arrive from 203.0.113.1.
        self.sup_a = Account.objects.create(title="A Supplier", is_supplier=True, send_back_sip=503)
        OriginationIp.objects.create(account=self.sup_a, title="sbc", ip="203.0.113.1")
        # Portal B: a number block whose Supplier lists no origination IPs, allocated to B's Client.
        self.portal_b = make_portal("Portal B")
        with use_tenant(self.portal_b.pk):
            sup_b = Account.objects.create(title="B Supplier", is_supplier=True)
            self.cli_b = Account.objects.create(title="B Client", is_client=True, client_kind="numbers")
            TerminationIp.objects.create(account=self.cli_b, title="pbx", ip="192.0.2.77")
            g = BillingGroup.objects.create(supplier=sup_b, title="B block", routing_type="voice", country=uk,
                                            currency=gbp)
            BillingGroupRate.objects.create(billing_group=g, channel="voice", slot=1, payment_terms=terms,
                                            rate_in=Decimal("0.06"), rate_out=Decimal("0.04"))
            services.add_numbers(g, ["442079469999"])
            services.allocate(Number.objects.filter(number="442079469999"), self.cli_b, terms)

    def test_call_from_portal_a_supplier_is_not_taken_by_portal_b(self):
        from voice.routing import authorise
        d = authorise(uuid="x-portal-1", to="442079469999", from_ip="203.0.113.1")
        self.assertNotEqual(d.client, "B Client", "portal A's call was connected to portal B's Client")
        self.assertFalse(any("192.0.2.77" in t for t in d.targets))
        self.assertFalse(d.allow, "with carry-on off, a number that isn't ours in portal A is sent back")

        self.assertEqual(d.sip_code, 503)

    def test_a_number_and_partial_match_stay_in_origin_portal(self):
        from crm.models import OriginationIp
        from inventory.models import BillingGroup
        from voice.routing import identify
        OriginationIp.objects.filter(account=self.sup_a).update(ip_type="A")
        BillingGroup.unscoped.filter(tenant_id=self.portal_b.pk).update(allow_partial_match=True)
        self.assertIsNone(identify("441234567890", "442079469999", "203.0.113.1"))
        self.assertIsNone(identify("441234567890", "4420794699991", "203.0.113.1"))
        self.assertEqual(identify("4420794699991", from_ip="198.18.0.9").tenant_id, self.portal_b.pk)

    def test_foreign_number_uses_origin_supplier_carry_on(self):
        from voice.routing import authorise
        self.sup_a.voice_onward = True
        self.sup_a.save(update_fields=["voice_onward"])
        with mock.patch("voice.routing._carry_on") as onward:
            authorise(uuid="x-portal-3", to="442079469999", from_ip="203.0.113.1", caller="+447700900123")
            onward.assert_called_once_with(self.sup_a, "442079469999", "x-portal-3", "203.0.113.1", "+447700900123")

    def test_call_from_unknown_ip_to_open_block_still_connects(self):
        # Guard: a block with no origination IPs still takes calls from IPs no portal has listed.
        from voice.routing import authorise
        d = authorise(uuid="x-portal-2", to="442079469999", from_ip="198.18.0.9")
        self.assertTrue(d.allow)
        self.assertEqual(d.client, "B Client")


class HandsetReplyStaysInItsPortal(PortalMixin, TestCase):
    """Issue #169: a handset's reply arriving on portal A's route (vendor) is matched to the newest message
    to that handset with the same sender ID in ANY portal. wholesale/engine.py match_reply() filters
    OutboundMessage by handset + sender only, and the router calls it with every portal open. When portal B
    messaged the same handset more recently with the same sender ID, the Reply is built with A's vendor and
    B's customer; the tenancy guard refuses to save it (CrossTenantError), the router logs "Bad deliver_sm",
    answers the vendor OK, and portal A's customer never gets the reply."""

    def setUp(self):
        from types import SimpleNamespace
        from decimal import Decimal
        from core.tenancy import use_tenant
        from tests.base import make_portal
        world(self)
        self.mine = engine.accept(self.cust_acc, fields(src="MyBank")).message
        engine.vendor_accepted(self.mine.pk, self.v1.pk, self.b1.pk, "555", Decimal("0.01"))
        self.portal_b, self.b = make_portal("Portal B"), SimpleNamespace()
        with use_tenant(self.portal_b.pk):
            from crm.models import Account
            from wholesale.models import BuyRate, Customer, SellRate, Vendor, VendorBind
            self.b.cust_acc = Account.objects.create(title="B Buyer")
            Customer.objects.create(account=self.b.cust_acc, balance=Decimal("10"))
            SellRate.objects.create(account=self.b.cust_acc, country=self.uk, rate=Decimal("0.030"))
            self.b.v1 = Account.objects.create(title="B Vendor")
            Vendor.objects.create(account=self.b.v1)
            BuyRate.objects.create(account=self.b.v1, country=self.uk, rate=Decimal("0.010"))
            self.b.b1 = VendorBind.objects.create(account=self.b.v1, title="bv1", host="127.0.0.1", port=1,
                                                  username="me", password="pw")
            later = engine.accept(self.b.cust_acc, fields(src="MyBank")).message
            engine.vendor_accepted(later.pk, self.b.v1.pk, self.b.b1.pk, "777", Decimal("0.01"))
        M.unscoped.filter(pk=later.pk).update(created_at=timezone.now() + timezone.timedelta(seconds=5))

    def test_reply_on_portal_a_route_goes_to_portal_a_customer(self):
        from core.tenancy import all_tenants
        from wholesale import pdu as wpdu
        mo = (b"\0" + bytes([1, 1]) + b"447700900123\0" + bytes([5, 0]) + b"MyBank\0" + bytes([0, 0, 0])
              + b"\0\0" + bytes([0, 0, 0, 0, 3]) + b"Yes")
        with all_tenants():  # how the router runs
            r = engine.vendor_reply(self.v1.pk, self.b1.pk, wpdu.parse_mo(mo))
        self.assertEqual(r.customer_id, self.cust_acc.pk, "portal A's reply went to portal B's customer")
        self.assertEqual(r.tenant_id, self.tenant.pk)

    def test_rewritten_sender_falls_back_to_this_route(self):
        from core.tenancy import all_tenants
        reply = dict(source="447700900123", destination="Rewritten", esm_class=0,
                     data_coding=0, payload=b"Yes", body="Yes")
        with all_tenants():
            saved = engine.vendor_reply(self.v1.pk, self.b1.pk, reply)
        self.assertEqual(saved.original_id, self.mine.pk)

    async def test_unexpected_reply_store_failure_requests_redelivery(self):
        link = wr.Link(None, self.b1, wr.BIND_TRX)
        link.writer = object()
        link.send = mock.AsyncMock()
        with mock.patch.object(wr.wpdu, "parse_deliver", return_value=(0, b"Yes", {})), \
                mock.patch.object(wr.wpdu, "parse_mo", return_value={}), \
                mock.patch.object(wr, "store_reply", new=mock.AsyncMock(side_effect=RuntimeError("private"))), \
                self.assertLogs(wr.logger, level="ERROR") as logs:
            await link._on_deliver(42, b"")
        link.send.assert_awaited_once_with(pdu(DELIVER_SM | RESP, 0x08, 42, b"\0"))
        self.assertIn(f"bind {self.b1.pk} portal {self.tenant.pk}", logs.output[0])
        self.assertNotIn("private", logs.output[0])


class OriginationIpBelongsToOnePortal(PortalMixin, TestCase):
    """Issue #170: nothing stops two portals listing the same origination IP. Voice decides the Supplier (and
    so the portal) from the caller's IP alone: voice/routing.py and voice/billing.py take
    OriginationIp.unscoped.filter(ip=...).first(), so with a shared IP, carry-on, send-backs and their records
    land in whichever portal's row the database returns first."""

    def setUp(self):
        from core.tenancy import use_tenant
        from crm.models import Account, OriginationIp
        from tests.base import make_portal
        sup_a = Account.objects.create(title="A Supplier", is_supplier=True)
        OriginationIp.objects.create(account=sup_a, title="sbc", ip="203.0.113.50")
        self.portal_b = make_portal("Portal B")
        with use_tenant(self.portal_b.pk):
            self.sup_b = Account.objects.create(title="B Supplier", is_supplier=True)

    def test_second_portal_cannot_list_the_same_ip(self):
        from django.core.exceptions import ValidationError
        from core.tenancy import use_tenant
        from crm.models import OriginationIp
        with use_tenant(self.portal_b.pk):
            with self.assertRaises(ValidationError):
                OriginationIp(account=self.sup_b, title="sbc", ip="203.0.113.50").full_clean()

    def test_direct_save_and_edit_cannot_claim_another_portals_ip(self):
        from django.core.exceptions import ValidationError
        from core.tenancy import use_tenant
        from crm.models import OriginationIp
        with use_tenant(self.portal_b.pk):
            row = OriginationIp.objects.create(account=self.sup_b, title="sbc", ip="203.0.113.51")
            row.ip = "203.0.113.50"
            with self.assertRaisesMessage(ValidationError, "already used by another portal"):
                row.save()
            row.refresh_from_db()
            self.assertEqual(row.ip, "203.0.113.51")

    def test_audit_distinguishes_shared_portals_from_local_reuse(self):
        from io import StringIO
        from django.core.management import call_command
        from core.tenancy import use_tenant
        from crm.models import OriginationIp
        original = OriginationIp.objects.get(ip="203.0.113.50")
        OriginationIp.objects.create(account=original.account, title="local", ip=original.ip)
        out = StringIO()
        call_command("check_origination_ips", stdout=out)
        self.assertNotIn(original.ip, out.getvalue())
        with use_tenant(self.portal_b.pk):
            row = OriginationIp.objects.create(account=self.sup_b, title="sbc", ip="203.0.113.51")
            # Simulate a legacy conflict predating model validation.
            OriginationIp.objects.filter(pk=row.pk).update(ip=original.ip)
        out = StringIO()
        call_command("check_origination_ips", stdout=out)
        self.assertIn(original.ip, out.getvalue())

    def test_same_portal_may_list_an_ip_twice(self):
        # Guard: inside one portal two Suppliers (or two rows) may share an IP, as today.
        from crm.models import Account, OriginationIp
        other = Account.objects.create(title="A Supplier 2", is_supplier=True)
        OriginationIp(account=other, title="sbc", ip="203.0.113.50").full_clean()


class NumbersFilteredByClientAreTheirsNow(PortalMixin, TestCase):
    """Issue #174: the Numbers page and its CSV, filtered by Client, list numbers the Client USED to hold and
    that are now allocated to someone else. inventory/views.py _numbers_qs() applies the client and the
    "still active" conditions in two separate .filter() calls on the multi-valued allocations relation, so
    Django joins allocations twice: "any allocation was this Client's" AND "any allocation is active".
    The "<Client> numbers" CSV can then hand one Client another Client's numbers. The double join (plus
    DISTINCT) is also the query the #149 CI hang sits in."""

    def setUp(self):
        from django.core.management import call_command
        from core.models import Country, Currency, PaymentTerms
        from crm.models import Account
        from inventory import services
        from inventory.models import BillingGroup, Number
        from tests.base import make_login
        call_command("seed_lookups", verbosity=0)
        self.client.force_login(make_login("owner", self.tenant))
        terms = PaymentTerms.objects.get(title="30/45")
        sup = Account.objects.create(title="Sup", is_supplier=True)
        g = BillingGroup.objects.create(supplier=sup, title="UK", country=Country.objects.get(name="United Kingdom"),
                                        currency=Currency.objects.get(code="GBP"))
        services.add_numbers(g, ["447700900301", "447700900302"])
        self.old = Account.objects.create(title="Old Client", is_client=True)
        new = Account.objects.create(title="New Client", is_client=True)
        moved, kept = Number.objects.get(number="447700900301"), Number.objects.get(number="447700900302")
        services.allocate([moved, kept], self.old, terms)
        services.unallocate([moved])
        services.allocate([moved], new, terms)

    def test_client_filter_lists_only_numbers_they_hold_now(self):
        page = self.client.get(f"/numbers/?client={self.old.pk}")
        self.assertEqual([n.number for n, _ in page.context["rows"]], ["447700900302"])
        csv = b"".join(self.client.get(f"/numbers/?client={self.old.pk}&export=csv").streaming_content).decode()
        self.assertNotIn("447700900301", csv, "Old Client's CSV lists a number now held by New Client")


class InboundHttpBadAddresses(PortalMixin, TestCase):
    """Issue #179: a Supplier's HTTP bind (/api/sms/inbound/) answers 500 when "to" is longer than the
    32-character column (the insert fails), and silently cuts a "from" longer than 32 characters, so the
    Client gets a different sender from the one the Supplier sent."""

    def setUp(self):
        from crm.models import HttpUser
        from tests.test_statements_binds import setup_world
        setup_world(self)
        self.user = HttpUser.objects.create(account=self.sup, title="http")

    def post(self, **data):
        self.client.raise_request_exception = False
        return self.client.post("/api/sms/inbound/", {"message": "hi", **data}, HTTP_X_API_KEY=self.user.api_key)

    def test_address_aliases_rejected_before_routing(self):
        from unittest.mock import patch
        from sms.models import Message
        before = Message.objects.count()
        with patch("sms.views.routing.receive") as receive:
            for key in ("to", "msisdn", "destination", "from", "sender", "source"):
                with self.subTest(key=key):
                    data = {"message": "hi", key: "9" * 33}
                    if key in ("from", "sender", "source"):
                        data["to"] = "447700900100"
                    response = self.client.get("/api/sms/inbound/", data, HTTP_X_API_KEY=self.user.api_key)
                    self.assertEqual(response.status_code, 400)
                    self.assertIn("32 characters", response.json()["error"])
            receive.assert_not_called()
        self.assertEqual(Message.objects.count(), before)

    def test_sender_at_limit_is_preserved(self):
        from sms.models import Message
        sender = "B" * 32
        response = self.post(to="447700900100", **{"from": sender})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(Message.objects.get(uuid=response.json()["id"]).source, sender)

    def test_overlong_destination_is_refused_not_500(self):
        r = self.post(to="447700900100" + "9" * 30, **{"from": "Bank"})
        self.assertEqual(r.status_code, 400, "an over-long destination crashed the request")
        self.assertIn("error", r.json())

    def test_overlong_sender_is_refused_not_cut(self):
        from sms.models import Message
        r = self.post(to="447700900100", **{"from": "B" * 40})
        self.assertEqual(r.status_code, 400, "an over-long sender was accepted and cut")
        self.assertFalse(Message.objects.filter(source="B" * 32).exists())

    def test_normal_inbound_still_goes(self):
        # Guard: an ordinary SMS to our number is accepted.
        r = self.post(to="447700900100", **{"from": "Bank"})
        self.assertEqual(r.status_code, 200)


@override_settings(INGEST_TOKEN="t")
class VoiceSetupBadNetworkAddress(TestCase):
    """Issue #183: call setup answers 500 when the network address isn't a bare IP (hostname, ip:port,
    [ipv6]), because the inet column lookup fails. It should be treated as "no origination IP known"."""

    def setUp(self):
        self.client.raise_request_exception = False

    def test_only_bare_addresses_identify_origins(self):
        from voice.routing import origin_ip
        for value in ("host.example", "192.0.2.1:5060", "[2001:db8::1]", "fe80::1%eth0", None, 1, []):
            with self.subTest(value=value):
                self.assertEqual(origin_ip(value), "")
        self.assertEqual(origin_ip("192.0.2.1"), "192.0.2.1")
        self.assertEqual(origin_ip("2001:db8::1"), "2001:db8::1")

    def test_route_api_with_odd_address_answers(self):
        for n, ip in enumerate(("sip.example.com", "1.2.3.4:5060", "[2001:db8::1]")):
            with self.subTest(ip=ip):
                r = self.client.post("/api/voice/route/?token=t", {"uuid": f"u{n}", "to": "447700900123", "ip": ip})
                self.assertEqual(r.status_code, 200)
                self.assertEqual(r.json()["action"], "reject")

    def test_dialplan_with_odd_address_answers(self):
        r = self.client.post("/api/voice/dialplan/?token=t", {
            "Hunt-Context": "public", "Unique-ID": "u9", "Caller-Destination-Number": "447700900123",
            "Hunt-Network-Addr": "sip.example.com"})
        self.assertEqual(r.status_code, 200)

    def test_bare_ip_still_answers(self):
        # Guard: an ordinary unknown IP gets a normal refusal.
        r = self.client.post("/api/voice/route/?token=t", {"uuid": "ok1", "to": "447700900123", "ip": "1.2.3.4"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["action"], "reject")


class SearchWithNulCharacter(PortalMixin, TestCase):
    """Issue #185: a NUL character in a list page's search box makes PostgreSQL refuse the query (500)."""

    def setUp(self):
        from tests.base import make_login
        self.client.force_login(make_login("owner", self.tenant))
        self.client.raise_request_exception = False

    def test_nul_in_search_loads_the_page(self):
        for page in ("/suppliers/", "/clients/", "/billing-groups/", "/settings/activity/"):
            with self.subTest(page=page):
                self.assertEqual(self.client.get(page, {"q": "a\x00b"}).status_code, 200)

    def test_normal_search_still_loads(self):
        for page in ("/suppliers/", "/clients/", "/billing-groups/", "/settings/activity/"):
            with self.subTest(page=page):
                self.assertEqual(self.client.get(page, {"q": "ab"}).status_code, 200)


@override_settings(INGEST_TOKEN="t")
class CdrIngestBadShapes(TestCase):
    """Issue #183 (CDR side): /ingest/freeswitch/ answers 500 for a CDR whose network address isn't a bare IP,
    or whose body isn't a JSON object. FreeSWITCH keeps failed CDRs and re-sends them every 2 minutes, so a
    500 here repeats forever; a CDR that can't be read should get a 400 (or be stored without the IP)."""

    def setUp(self):
        self.client.raise_request_exception = False

    def post(self, body):
        import json
        return self.client.post("/ingest/freeswitch/?token=t", data=json.dumps(body), content_type="application/json")

    def cdr(self, **kw):
        v = {"uuid": "c1", "start_epoch": "1766150000", "answer_epoch": "1766150002", "end_epoch": "1766150010",
             "billsec": "8", "duration": "10", "destination_number": "447700900123", "caller_id_number": "4420",
             "hangup_cause": "NORMAL_CLEARING", "hangup_cause_q850": "16", "sip_network_ip": "1.2.3.4"}
        v.update(kw)
        return {"variables": v, "callflow": [{"caller_profile": {"destination_number": "447700900123"}}]}

    def test_cdr_with_odd_network_address_is_not_500(self):
        self.assertLess(self.post(self.cdr(uuid="c2", sip_network_ip="host.example")).status_code, 500)

    def test_cdr_that_is_not_an_object_is_refused(self):
        for body in ([], "x", {"variables": []}, {"callflow": [1]}, {"callflow": [{"caller_profile": []}]}):
            with self.subTest(body=body):
                self.assertEqual(self.post(body).status_code, 400)

    def test_normal_cdr_still_taken(self):
        self.assertEqual(self.post(self.cdr()).status_code, 200)


class SmppGenericNackFromPartner(TestCase):
    """Weekly review 20 Dec, issue #227: when a partner answers our deliver_sm with generic_nack (SMPP 3.4
    section 4.3: "the PDU could not be processed"), the in-flight entry isn't released. We wait the full
    DELIVERY_TIMEOUT and then resend the same PDU, which gets nacked again: a loop with 30 s of dead
    time per try. A generic_nack for that sequence should be treated as that PDU's (failed) answer."""

    def test_generic_nack_answers_the_inflight_receipt(self):
        from tests.test_smpp_workers import FakeWriter
        from sms import smpp_server
        from sms.smpp_server import Session, SmppServer, GENERIC_NACK

        async def run():
            s = Session(SmppServer(), None, FakeWriter())
            s.dlr_inflight[7] = (42, asyncio.get_running_loop().time())
            with mock.patch.object(smpp_server, "wholesale_dlr_result", mock.AsyncMock()) as result:
                await s.handle(GENERIC_NACK, 0x03, 7, b"")
                self.assertEqual(s.dlr_inflight, {}, "generic_nack left the receipt in flight")
                result.assert_awaited_once()
                self.assertFalse(result.await_args.args[1])

        asyncio.run(run())


    def test_nack_reports_each_pending_delivery_once(self):
        from tests.test_smpp_workers import FakeWriter
        from sms import smpp_server as smpp

        async def run():
            for pending, callback, status, expected in (
                ("inflight", "delivery_result", 3, (42, False, "SMPP error 0x03", "smpp:0x03")),
                ("reply_inflight", "wholesale_reply_result", 3, (42, False, "SMPP error 0x03", "smpp:0x03")),
                ("receipt_inflight", "supplier_receipt_result", 0, (42, False)),
                ("inflight", "delivery_throttled", 0x58, (42, "smpp:0x58")),
            ):
                with self.subTest(pending=pending, status=status):
                    session = smpp.Session(smpp.SmppServer(), None, FakeWriter())
                    entries = getattr(session, pending)
                    entries[7] = (42, asyncio.get_running_loop().time())
                    if pending == "inflight":
                        session.parts.sent(42, 1)
                    with mock.patch.object(smpp, callback, mock.AsyncMock()) as result:
                        await session.handle(smpp.GENERIC_NACK, status, 8, b"")
                        self.assertIn(7, entries)
                        result.assert_not_awaited()
                        with self.assertLogs("smpp", level="WARNING") as logs:
                            await session.handle(smpp.GENERIC_NACK, status, 7, b"")
                        self.assertIn(f"status=0x{status:02X}", logs.output[0])
                        self.assertNotIn(7, entries)
                        await session.handle(smpp.GENERIC_NACK, status, 7, b"")
                        result.assert_awaited_once_with(*expected)

        asyncio.run(run())


class WholesaleValidityPeriod(PortalMixin, TestCase):
    """Weekly review 20 Dec, issue #228: submit_sm validity_period is parsed (wholesale/pdu.py) but thrown away.
    A one-time code sent with a 5-minute validity that waits in our queue (busy or throttled Client) is still
    sent after it has expired, and the validity is never passed on to the Client either."""

    def setUp(self):
        world(self)

    def test_queued_message_past_its_validity_is_not_sent(self):
        from datetime import timedelta
        from wholesale import router
        r = engine.accept(self.cust_acc, dict(source="Bank", destination="447700900123", payload=b"code 1234",
                                              body="code 1234", registered_delivery=1,
                                              validity="000000000500000R"))  # relative: 5 minutes
        M.objects.filter(pk=r.message.pk).update(status=M.QUEUED, next_attempt_at=timezone.now())
        later = timezone.now() + timedelta(minutes=6)  # move the clock on, so an expiry saved at acceptance counts
        with mock.patch("django.utils.timezone.now", return_value=later):
            self.assertFalse(router._claim_submit(r.message.pk), "an expired message was claimed for sending")

            self.assertNotIn(r.message.pk, [m.pk for m in router._due_messages([])])
            engine.expire_unanswered()
            r.message.refresh_from_db()
            self.assertEqual((r.message.status, r.message.stat), (M.EXPIRED, "EXPIRED"))
            self.assertEqual(r.message.dlr_state, M.DLR_PENDING)
            self.assertEqual(r.message.charged, 0)

    def test_validity_formats_and_remaining_lifetime(self):
        from datetime import datetime, timedelta, timezone as tz
        from wholesale.pdu import remaining_validity, validity_deadline
        now = datetime(2026, 1, 31, 12, tzinfo=tz.utc)
        end = now + timedelta(minutes=5)
        for value in ("000000000500000R", "260131130500004+", "260131110500004-"):
            self.assertEqual(validity_deadline(value, now), end)
        self.assertEqual(validity_deadline("000100000000000R", now), now.replace(month=2, day=28))
        for value in ("", "bad", "260231120000000+", "000000000500001R", "260131120000049+"):
            self.assertIsNone(validity_deadline(value, now))
        self.assertEqual(remaining_validity(end, now + timedelta(seconds=61)), "000000000359000R")
        self.assertIsNone(remaining_validity(end, end))
        self.assertEqual(remaining_validity(None, now), "")

    def test_send_rechecks_deadline_after_reserving(self):
        from datetime import timedelta
        from types import SimpleNamespace
        from wholesale import router, pdu

        async def run():
            start = timezone.now()
            msg = SimpleNamespace(pk=1, source="Bank", destination="447700900123", part_ref=None,
                                  esm_class=0, data_coding=0, payload=b"hi", expires_at=start + timedelta(minutes=5))
            bind = SimpleNamespace(pk=2, account_id=3, src_ton=None, src_npi=None)
            link = SimpleNamespace(bind=bind, has_capacity=lambda: True, reserving=0,
                                   submit=mock.AsyncMock(return_value=(0, b"")))
            worker = SimpleNamespace(inflight={1})
            with (mock.patch.object(router, "claim_submit", mock.AsyncMock(return_value=True)),
                  mock.patch.object(router, "accepted", mock.AsyncMock()),
                  mock.patch.object(router, "expire_reserved", mock.AsyncMock()) as expire,
                  mock.patch.object(router.timezone, "now", return_value=start + timedelta(minutes=2)) as clock):
                await router.Router.send(worker, link, msg, SimpleNamespace(buy_rate=1))
                link.submit.assert_awaited_once()
                body = link.submit.await_args.args[0]
                self.assertEqual(pdu.parse_submit_raw(body)["validity"], "000000000300000R")
                expire.assert_not_awaited()
                clock.return_value = msg.expires_at
                worker.inflight.add(1)
                await router.Router.send(worker, link, msg, SimpleNamespace(buy_rate=1))
                expire.assert_awaited_once_with(1)
                link.submit.assert_awaited_once()
                self.assertFalse(worker.inflight)

        asyncio.run(run())

    def test_validity_is_passed_on_to_the_client(self):
        from wholesale.pdu import parse_submit_raw, submit_sm
        body = submit_sm("Bank", 5, 0, "447700900123", 0, 0, b"hi", registered=1, validity="000000000500000R")
        self.assertEqual(parse_submit_raw(body)["validity"], "000000000500000R")


@override_settings(INGEST_TOKEN="t0k", VOICE_MAX_CALL_HOURS=4)
class VoiceHardCallLimit(PortalMixin, TestCase):
    """Weekly review 20 Dec, issue #230: a call with no Max duration set gets no hang-up timer at all, and
    carried-on calls never get one. ActiveCall treats a call as finished after VOICE_MAX_CALL_HOURS (for
    "Max calls at once" and range limits), so a call still up after that stops counting while it is still
    using the Client's channel. Every bridged call should be cut at VOICE_MAX_CALL_HOURS at the latest."""

    from tests.test_voice_switch import DialplanTests as _D
    setUp = _D.setUp
    ask = _D.ask

    def test_call_with_no_max_duration_still_gets_the_hard_limit(self):
        from tests.test_voice_switch import actions, fs_post
        acts = actions(self.ask(fs_post("442079460000", uuid="hard-1")).content)
        self.assertIn(("set", "execute_on_answer=sched_hangup +14400 ALLOTTED_TIMEOUT"), acts)

    def test_carried_call_sets_one_timer_before_failover(self):
        from types import SimpleNamespace
        from voice.dialplan import carry_on_actions
        legs = [SimpleNamespace(client_id=i, trunk_bridge=f"synthetic-{i}") for i in (1, 2)]
        decision = SimpleNamespace(number="442079460000", supplier_id=1, legs=legs, max_seconds=0)
        acts = carry_on_actions(decision, "timer")
        self.assertEqual(acts[-1], ("transfer", "442079460000 XML onward"))
        decision.legs = legs[1:]
        acts += carry_on_actions(decision, "timer", resumed=True)
        timer = ("set", "execute_on_answer=sched_hangup +14400 ALLOTTED_TIMEOUT")
        self.assertEqual(acts.count(timer), 1)
        self.assertLess(acts.index(timer), acts.index(("bridge", "synthetic-1")))
        self.assertIn(("bridge", "synthetic-2"), acts)


class BadIdsAndBackLinks(PortalMixin, TestCase):
    """Break-it round 20 Dec, issue #242: junk ids in a bulk form raise a 500, and `back` is followed to any
    site. Non-numeric ids should be ignored; `back` only followed when it stays on this site."""

    def setUp(self):
        from tests.base import make_login
        self.client.force_login(make_login("owner242", self.tenant))

    def test_non_numeric_number_ids_are_ignored(self):
        r = self.client.post("/numbers/bulk/", {"action": "allocate", "ids": ["abc"]})
        self.assertEqual(r.status_code, 302)

    def test_non_numeric_billing_group_ids_are_ignored(self):
        r = self.client.post("/billing-groups/", {"action": "block", "ids": ["abc"]})
        self.assertLess(r.status_code, 500)

    def test_back_link_never_leaves_the_site(self):
        for back in ("https://evil.example/", "//evil.example/"):
            for url, data in (("/numbers/bulk/", {"action": "allocate", "ids": []}), ("/ui/", {})):
                with self.subTest(url=url, back=back):
                    r = self.client.post(url, {**data, "back": back})
                    self.assertNotIn("evil.example", r.get("Location", ""))

    def test_valid_ids_and_local_back_links(self):
        from django.test import RequestFactory
        from core.params import safe_back, valid_ids

        self.assertEqual(valid_ids(["12", "abc", "-1", str(2 ** 64), "", " 7 "]), [12, 7])
        factory = RequestFactory()
        for back in ("/numbers/?page=2", "https://testserver/numbers/"):
            request = factory.post("/ui/", {"back": back})
            self.assertEqual(safe_back(request, "dashboard"), back)
        for back in ("https://evil.example/", "//evil.example/", "javascript:alert(1)"):
            request = factory.post("/ui/", {"back": back})
            self.assertEqual(safe_back(request, "dashboard"), "dashboard")


@override_settings(INGEST_TOKEN="t0k")
class VoiceCallIdWithNul(PortalMixin, TestCase):
    """Break-it round 20 Dec, issue #249: a call id (uuid) with a NUL byte makes every voice machine endpoint
    answer 500 (PostgreSQL text can't hold NUL). A bad call id should be refused cleanly, never 500; for CDRs a
    500 also makes FreeSWITCH re-send the CDR every 2 minutes forever."""

    from tests.test_voice_onward import CarryOnTests as _C
    _setup = _C.setUp

    def setUp(self):
        self._setup()  # a Supplier with an origination IP and Clients, so call setup reaches the database
        self.client.raise_request_exception = False

    def test_dialplan(self):
        from tests.test_voice_switch import fs_post
        r = self.client.post("/api/voice/dialplan/?token=t0k", fs_post("447700900555", uuid="a\x00b"))
        self.assertLess(r.status_code, 500)

    def test_route_and_hangup(self):
        for url, data in (("/api/voice/route/", {"uuid": "a\x00b", "to": "447700900555", "ip": "203.0.113.1"}),
                          ("/api/voice/hangup/", {"uuid": "a\x00b"})):
            with self.subTest(url=url):
                self.assertLess(self.client.post(url + "?token=t0k", data).status_code, 500)

    def test_cdr_ingest_refuses_with_400(self):
        import json
        v = {"uuid": "c\x00", "start_epoch": "1766150000", "answer_epoch": "1766150002", "end_epoch": "1766150010",
             "billsec": "8", "duration": "10", "destination_number": "447700900123", "caller_id_number": "4420",
             "hangup_cause": "NORMAL_CLEARING", "hangup_cause_q850": "16", "sip_network_ip": "1.2.3.4"}
        r = self.client.post("/ingest/freeswitch/?token=t0k", data=json.dumps({"variables": v, "callflow": []}),
                             content_type="application/json")
        self.assertEqual(r.status_code, 400)

    def test_invalid_ids_never_reach_routing_or_hangup(self):
        from tests.test_voice_switch import actions, fs_post
        with (mock.patch("voice.routing.authorise") as route, mock.patch("voice.routing.hangup") as hangup,
              mock.patch("voice.dialplan.authorise") as admit):
            for value in ("", "a\x00b", "a" * 65, " spaced ", "abc\n", "call/1", "café"):
                with self.subTest(value=value):
                    r = self.client.post("/api/voice/dialplan/?token=t0k", fs_post("447700900555", uuid=value))
                    self.assertEqual(r.status_code, 200)
                    steps = actions(r.content)
                    self.assertIn(("respond", "503 Service Unavailable"), steps)
                    self.assertIn(("set", "sip_rh_Reason=Q.850;cause=34"), steps)
                    self.assertNotIn("bridge", dict(steps))
                    r = self.client.get("/api/voice/route/", {"token": "t0k", "uuid": value, "to": "447700900555"})
                    self.assertEqual((r.json()["action"], r.json()["sip_code"]), ("reject", 503))
                    r = self.client.post("/api/voice/hangup/?token=t0k", {"uuid": value})
                    self.assertEqual(r.status_code, 400)
            route.assert_not_called()
            admit.assert_not_called()
            hangup.assert_not_called()

    def test_valid_id_reaches_hangup_unchanged(self):
        value = "A9._:-" + "z" * 58
        with mock.patch("voice.routing.hangup") as hangup:
            r = self.client.post("/api/voice/hangup/?token=t0k", {"uuid": value})
            self.assertEqual(r.status_code, 200)
            hangup.assert_called_once_with(value)

    def test_cdr_invalid_id_cannot_fall_back_to_core_uuid(self):
        import json
        for value in (None, 123, [], "", "a" * 65, "bad id"):
            cdr = {"core-uuid": "core", "variables": {"uuid": value, "start_epoch": "1766150000"}}
            r = self.client.post("/ingest/freeswitch/?token=t0k", data=json.dumps(cdr),
                                 content_type="application/json")
            self.assertEqual(r.status_code, 400)
