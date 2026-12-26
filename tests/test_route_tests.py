"""Route tests: "Send test SMS" / "Place test call" on one exact client connection.

Each kind goes out the real way (router to a fake client SMSC, client push to a fake client server, the SMPP
server's deliveries, an HTTP request, the voice switch's job folder) and comes back with the real code. Tests
never become traffic: no SMS records, outbound messages or call records are made.
"""
import asyncio
import json
import os
import shutil
import subprocess
import tempfile
import threading
import time as _time
from datetime import timedelta
from pathlib import Path
from unittest import mock

from asgiref.sync import async_to_sync
from django.test import SimpleTestCase, TestCase, TransactionTestCase, override_settings
from django.utils import timezone

from core.models import Profile
from crm.models import ClientSmsc, HttpEndpoint, SmppUser, TerminationIp
from routetests import service
from routetests.models import RouteTest as T
from sms.models import Message
from tests.base import PortalMixin, make_login, stop_loop
from tests.explain_audit import missing
from tests.test_client_push import FakeClientServer, world as numbers_world
from tests.test_wholesale import FakeVendor, world as wholesale_world
from voice.models import Call
from wholesale.models import OutboundMessage, VendorBind

ROOT = Path(__file__).resolve().parent.parent


def wait(cond, secs=8):
    end = _time.time() + secs
    while _time.time() < end:
        if cond():
            return True
        _time.sleep(0.05)
    return False


# The synthetic SMPP carrier listens on loopback only.
@override_settings(APP_ENV="production", OUTBOUND_ALLOW_HOSTS=["127.0.0.1"])
class OutboundBindTests(PortalMixin, TransactionTestCase):
    """Wholesale router: one submit_sm on exactly the bind picked, and the client's receipt matched back."""

    def setUp(self):
        wholesale_world(self)
        self.owner = make_login("owner", self.tenant)
        from wholesale.router import Router
        self.loop = asyncio.new_event_loop()
        self.good, self.bad = FakeVendor(), FakeVendor(refuse=0x45)
        self.loop.run_until_complete(self.good.start())
        self.loop.run_until_complete(self.bad.start())
        VendorBind.objects.filter(pk=self.b2.pk).update(port=self.good.port)  # the dearer one
        VendorBind.objects.filter(pk=self.b1.pk).update(port=self.bad.port)
        self.router = Router(poll=0.05, reload_every=0.5)
        self.loop.run_until_complete(self.router.start())
        self.thread = threading.Thread(target=self.loop.run_forever, daemon=True)
        self.thread.start()
        self.assertTrue(wait(lambda: VendorBind.objects.filter(bound=True).count() == 2))

    def tearDown(self):
        asyncio.run_coroutine_threadsafe(self.router.stop(), self.loop).result(2)
        _time.sleep(0.2)
        stop_loop(self.loop, self.thread)

    def test_test_sms_goes_on_that_bind_only_and_gets_its_receipt(self):
        self.client.force_login(self.owner)
        r = self.client.post(f"/tests/new/vendor-bind/{self.b2.pk}/",
                             {"destination": "+44 7700 900123", "source": "MyBank", "text": "Route test"})
        t = T.objects.get()
        self.assertRedirects(r, f"/tests/{t.pk}/", fetch_redirect_response=False)
        self.assertTrue(wait(lambda: T.objects.get().state == T.DONE))
        t.refresh_from_db()
        self.assertEqual((t.answer_code, t.receipt_stat, t.outcome), ("smpp:0x00", "DELIVRD", "Delivered"))
        self.assertEqual(t.remote_id, format(self.good.n, "x"))  # their hex id; the receipt used decimal
        self.assertIsNotNone(t.receipt_ms)
        self.assertEqual(self.good.received[0]["destination"], "447700900123")
        self.assertEqual(self.good.received[0]["payload"], b"Route test")
        self.assertEqual(self.bad.received, [])               # the cheaper bind was never tried
        self.assertEqual(OutboundMessage.objects.count(), 0)  # not traffic
        self.assertEqual(VendorBind.objects.get(pk=self.b2.pk).unmatched_dlrs, 0)
        page = self.client.get(f"/tests/{t.pk}/").content.decode()
        self.assertIn("Delivered", page)
        self.assertEqual(missing(page, "route_test_detail"), [])

    def test_refusal_shows_their_code_and_no_failover(self):
        t = service.start(self.owner, "vendor-bind", self.b1, "447700900123", "MyBank", "x")
        self.assertTrue(wait(lambda: T.objects.get(pk=t.pk).state == T.FAILED))
        t.refresh_from_db()
        self.assertEqual(t.answer_code, "smpp:0x45")
        self.assertEqual(self.good.received, [])

    def test_bind_that_is_down_fails_with_not_connected(self):
        VendorBind.objects.filter(pk=self.b1.pk).update(enabled=False)
        self.assertTrue(wait(lambda: not VendorBind.objects.get(pk=self.b1.pk).bound))
        t = service.start(self.owner, "vendor-bind", self.b1, "447700900123", "MyBank", "x")
        T.objects.filter(pk=t.pk).update(created_at=timezone.now() - timedelta(seconds=20))
        self.assertTrue(wait(lambda: T.objects.get(pk=t.pk).state == T.FAILED))
        self.assertEqual(T.objects.get(pk=t.pk).answer_code, "net:down")


# The synthetic SMPP carrier listens on loopback only.
@override_settings(APP_ENV="production", OUTBOUND_ALLOW_HOSTS=["127.0.0.1"])
class ClientSmscTests(PortalMixin, TransactionTestCase):
    def setUp(self):
        numbers_world(self)
        self.owner = make_login("owner", self.tenant)
        self.loop = asyncio.new_event_loop()
        self.thread = None

    def tearDown(self):
        if self.thread:
            asyncio.run_coroutine_threadsafe(self.push.stop(), self.loop).result(3)
            _time.sleep(0.1)
            stop_loop(self.loop, self.thread)

    def go(self, fake):
        from sms.client_push import PushManager
        self.loop.run_until_complete(fake.start())
        self.smsc = ClientSmsc.objects.create(account=self.cust, title="Dream server", host="127.0.0.1",
                                              port=fake.port, username="Konekta720", password="Mkmahir7")
        self.push = PushManager(reload_every=0.3)

        async def start():
            self.push.start()
        self.loop.run_until_complete(start())
        self.thread = threading.Thread(target=self.loop.run_forever, daemon=True)
        self.thread.start()
        self.assertTrue(wait(lambda: ClientSmsc.objects.get().bound))

    def test_sent_as_submit_sm_and_their_answer_recorded(self):
        fake = FakeClientServer()
        self.go(fake)
        t = service.start(self.owner, "client-smsc", self.smsc, "447378195842", "Bank", "Hello test")
        self.assertTrue(wait(lambda: T.objects.get(pk=t.pk).state == T.DONE))
        t.refresh_from_db()
        self.assertEqual((t.answer_code, t.outcome), ("smpp:0x00", "Accepted"))
        self.assertEqual(fake.received[0]["body"], "Hello test")
        self.assertEqual(Message.objects.count(), 0)

    def test_refusal(self):
        self.go(FakeClientServer(submit_status=0x45))
        t = service.start(self.owner, "client-smsc", self.smsc, "447378195842", "Bank", "x")
        self.assertTrue(wait(lambda: T.objects.get(pk=t.pk).state == T.FAILED))
        self.assertEqual(T.objects.get(pk=t.pk).answer_code, "smpp:0x45")


class ClientBindToUsTests(PortalMixin, TestCase):
    def setUp(self):
        numbers_world(self)
        self.owner = make_login("owner", self.tenant)

    def test_handed_out_with_their_messages_and_answer_recorded(self):
        from sms.smpp_server import delivery_result, due_for
        t = service.start(self.owner, "smpp-user", self.their_login, "447378195842", "Bank", "Hi")
        got = async_to_sync(due_for)(self.their_login.pk, [])
        self.assertEqual(got, [(f"t{t.pk}", "Bank", "447378195842", "Hi")])
        self.assertEqual(async_to_sync(due_for)(self.their_login.pk, [f"t{t.pk}"]), [])  # only once
        async_to_sync(delivery_result)(f"t{t.pk}", False, "SMPP error 0x08", "smpp:0x08")
        t.refresh_from_db()
        self.assertEqual((t.state, t.answer_code), (T.FAILED, "smpp:0x08"))

    def test_supplier_binds_cant_be_tested(self):
        sup = SmppUser.objects.get(username="supbind")
        self.client.force_login(self.owner)
        r = self.client.get(f"/tests/new/smpp-user/{sup.pk}/")
        self.assertContains(r, "Only a client")
        self.client.post(f"/tests/new/smpp-user/{sup.pk}/", {"destination": "447378195842", "source": "B",
                                                             "text": "x"})
        self.assertEqual(T.objects.count(), 0)

    def test_not_picked_up_means_not_connected(self):
        t = service.start(self.owner, "smpp-user", self.their_login, "447378195842", "Bank", "Hi")
        T.objects.filter(pk=t.pk).update(created_at=timezone.now() - timedelta(minutes=2))
        t = service.refresh(T.objects.get(pk=t.pk))
        self.assertEqual((t.state, t.answer_code), (T.FAILED, "net:down"))


@override_settings(APP_ENV="production")
class HttpEndpointTests(PortalMixin, TestCase):
    def setUp(self):
        numbers_world(self)
        self.owner = make_login("owner", self.tenant)
        self.ep = HttpEndpoint.objects.create(account=self.cust, title="hook", url="https://example.com/h")

    def test_answer_code_straight_away(self):
        from tests.test_customer_url_guard import resolves_to
        with resolves_to("93.184.216.34"), \
                mock.patch("routetests.service.requests.post", return_value=mock.Mock(status_code=200, text="ok")) as p:
            t = service.start(self.owner, "http-endpoint", self.ep, "447378195842", "Bank", "Hi")
        self.assertEqual(p.call_args.kwargs["data"]["to"], "447378195842")
        self.assertEqual((t.state, t.answer_code), (T.DONE, "http:200"))
        with resolves_to("93.184.216.34"), \
                mock.patch("routetests.service.requests.post", return_value=mock.Mock(status_code=503, text="busy")):
            t = service.start(self.owner, "http-endpoint", self.ep, "447378195842", "Bank", "Hi again")
        self.assertEqual((t.state, t.answer_code, t.answer_note), (T.FAILED, "http:503", "busy"))
        self.assertEqual(Message.objects.count(), 0)


class CallTests(PortalMixin, TestCase):
    def setUp(self):
        numbers_world(self)
        self.owner = make_login("owner", self.tenant)
        self.tip = TerminationIp.objects.create(account=self.cust, title="Dream SBC", ip="203.0.113.20:5080")
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)

    def test_job_then_call_record_kept_with_the_test(self):
        with self.settings(APP_ENV="production", CALLTEST_DIR=self.dir):
            self.client.force_login(self.owner)
            r = self.client.get(f"/tests/new/termination-ip/{self.tip.pk}/")
            self.assertEqual(missing(r.content.decode(), "route_test_new"), [])
            self.client.post(f"/tests/new/termination-ip/{self.tip.pk}/",
                             {"destination": "447378195842", "source": "447700900123", "hold_seconds": "5"})
            t = T.objects.get()
            job = (Path(self.dir) / "jobs" / f"{t.token.hex}.job").read_text()
            self.assertIn(f"uuid={t.call_uuid}\n", job)
            self.assertIn("number=447378195842\n", job)
            self.assertIn("target=203.0.113.20:5080\n", job)
            self.assertIn("hold=5\n", job)
            # the voice switch picks it up
            (Path(self.dir) / "state" / f"{t.token.hex}.json").write_text(
                json.dumps({"state": "dialling", "started": int(_time.time())}))
            self.assertEqual(service.refresh(t).state, T.SENT)
            # ... and its call record arrives like any other call's
            now = int(_time.time() * 1_000_000)
            cdr = {"variables": {"uuid": t.call_uuid, "destination_number": "447378195842",
                                 "start_uepoch": str(now), "answer_uepoch": str(now + 2_400_000),
                                 "end_uepoch": str(now + 7_400_000), "duration": "7", "billsec": "5",
                                 "progress_mediamsec": "900", "hangup_cause": "NORMAL_CLEARING",
                                 "hangup_cause_q850": "16", "sip_term_status": "200",
                                 "remote_media_ip": "203.0.113.20", "rtp_audio_in_mos": "4.41"}}
            with self.settings(INGEST_TOKEN="tok"):
                r = self.client.post("/ingest/freeswitch/?token=tok", json.dumps(cdr), content_type="application/json")
            self.assertEqual(r.status_code, 200)
            t.refresh_from_db()
            self.assertEqual((t.state, t.sip_code, t.billsec, t.pdd_ms, t.outcome), (T.DONE, 200, 5, 900, "Answered"))
            self.assertEqual(t.answer_ms, 2400)
            self.assertEqual(Call.objects.count(), 0)  # not a call record
            page = self.client.get(f"/tests/{t.pk}/").content.decode()
            self.assertIn("Answered, stayed on 5 s", page)
            self.assertEqual(missing(page, "route_test_detail"), [])

    def test_answered_call_hung_up_within_a_second_still_counts_as_answered(self):
        with self.settings(APP_ENV="production", CALLTEST_DIR=self.dir):
            t = service.start(self.owner, "termination-ip", self.tip, "447378195842", "447700900123")
        service.take_cdr({"uuid": t.call_uuid, "start": timezone.now(), "answer": timezone.now(), "end": timezone.now(),
                          "duration": 0, "billsec": 0, "hangup_cause": "NORMAL_CLEARING", "hangup_cause_q850": 16})
        t.refresh_from_db()
        self.assertEqual((t.state, t.sip_code, t.outcome), (T.DONE, 200, "Answered"))

    def test_failed_call_from_the_switch_result(self):
        with self.settings(APP_ENV="production", CALLTEST_DIR=self.dir):
            t = service.start(self.owner, "termination-ip", self.tip, "447378195842", "447700900123", hold_seconds=5)
            (Path(self.dir) / "state" / f"{t.token.hex}.json").write_text(json.dumps(
                {"state": "done", "started": int(_time.time()) - 120, "ended": int(_time.time()) - 100,
                 "result": "-ERR USER_BUSY"}))
            t = service.refresh(t)
            self.assertEqual((t.state, t.answer_code, t.hangup_cause_q850), (T.FAILED, "q850:17", 17))

    def test_switch_not_running(self):
        with self.settings(APP_ENV="production", CALLTEST_DIR=self.dir):
            t = service.start(self.owner, "termination-ip", self.tip, "447378195842", "447700900123")
            T.objects.filter(pk=t.pk).update(created_at=timezone.now() - timedelta(minutes=2))
            t = service.refresh(T.objects.get(pk=t.pk))
            self.assertEqual(t.state, T.FAILED)
            self.assertIn("didn't pick up", t.answer_note)

    @override_settings(APP_ENV="staging", OUTBOUND_ALLOW_HOSTS=[])
    def test_test_copy_only_calls_local_addresses(self):
        TerminationIp.objects.filter(pk=self.tip.pk).update(ip="8.8.8.8")
        self.tip.refresh_from_db()
        with self.settings(CALLTEST_DIR=self.dir):
            t = service.start(self.owner, "termination-ip", self.tip, "447378195842", "447700900123")
        self.assertEqual((t.state, t.answer_code), (T.FAILED, "net:blocked"))
        self.assertFalse((Path(self.dir) / "jobs").exists() and any((Path(self.dir) / "jobs").iterdir()))


class PageTests(PortalMixin, TestCase):
    def setUp(self):
        numbers_world(self)
        self.owner = make_login("owner", self.tenant)
        self.smsc = ClientSmsc.objects.create(account=self.cust, title="Dream server", host="203.0.113.9",
                                              username="u", password="p")
        TerminationIp.objects.create(account=self.cust, title="SBC", ip="203.0.113.20")

    def test_form_checks(self):
        self.client.force_login(self.owner)
        r = self.client.post(f"/tests/new/client-smsc/{self.smsc.pk}/",
                             {"destination": "12", "source": "A very long sender", "text": "x" * 161})
        self.assertContains(r, "international format")
        self.assertContains(r, "Up to 11 letters")
        self.assertContains(r, "Keep it to one SMS")
        r = self.client.post(f"/tests/new/client-smsc/{self.smsc.pk}/",
                             {"destination": "447378195842", "source": "Bank", "text": "Привет" * 12})
        self.assertContains(r, "70 characters")
        self.assertEqual(T.objects.count(), 0)

    def test_pages_are_explained_and_linked(self):
        self.client.force_login(self.owner)
        r = self.client.get(f"/tests/new/client-smsc/{self.smsc.pk}/")
        page = r.content.decode()
        self.assertIn('value="447378195842"', page)  # one of their numbers
        self.assertEqual(missing(page, "route_test_new"), [])
        service.start(self.owner, "client-smsc", self.smsc, "447378195842", "Bank", "x")
        for url, key in (("/tests/", "route_tests"), (f"/tests/new/client-smsc/{self.smsc.pk}/", "route_test_new")):
            r = self.client.get(url)
            self.assertEqual(r.status_code, 200)
            self.assertEqual(missing(r.content.decode(), key), [], url)
        acc = self.client.get(f"/accounts/{self.cust.pk}/?tab=connections").content.decode()
        self.assertIn(f"/tests/new/client-smsc/{self.smsc.pk}/", acc)
        self.assertIn(f"/tests/new/smpp-user/{self.their_login.pk}/", acc)
        self.assertNotIn(f"/tests/new/smpp-user/{SmppUser.objects.get(username='supbind').pk}/", acc)
        self.assertIn("/tests/new/termination-ip/", self.client.get(f"/accounts/{self.cust.pk}/?tab=voice").content.decode())

    def test_start_a_test_from_the_route_tests_page(self):
        self.client.force_login(self.owner)
        page = self.client.get("/tests/").content.decode()
        self.assertIn("Start a test", page)
        self.assertIn(f'value="client-smsc:{self.smsc.pk}"', page)
        self.assertIn(f'value="smpp-user:{self.their_login.pk}"', page)
        self.assertNotIn(f'value="smpp-user:{SmppUser.objects.get(username='supbind').pk}"', page)  # Supplier
        self.assertIn("termination-ip:", page)
        self.assertIn("Supplier connections can't be tested", page)
        self.assertEqual(missing(page, "route_tests"), [])
        r = self.client.get("/tests/start/", {"connection": f"client-smsc:{self.smsc.pk}"})
        self.assertRedirects(r, f"/tests/new/client-smsc/{self.smsc.pk}/?from=tests", fetch_redirect_response=False)
        form = self.client.get(r["Location"]).content.decode()
        self.assertIn('value="447378195842"', form)
        self.assertIn('href="/tests/"', form)  # Cancel goes back to Route tests
        self.assertRedirects(self.client.get("/tests/start/", {"connection": "nonsense"}),
                             "/tests/?error=pick#start", fetch_redirect_response=False)
        self.assertEqual(self.client.get("/tests/start/", {"connection": "client-smsc:99999"}).status_code, 404)

    def test_route_tests_page_with_nothing_to_test_says_what_to_do(self):
        from tests.base import make_portal
        other = make_portal("Empty")
        self.client.force_login(make_login("emptyowner", other))
        page = self.client.get("/tests/").content.decode()
        self.assertIn("No Client connections to test yet", page)
        self.assertIn('href="/clients/"', page)
        self.assertEqual(missing(page, "route_tests"), [])

    def test_who_can_run_tests(self):
        readonly = make_login("ro", self.tenant, role=Profile.ROLE_MEMBER, can_edit=False)
        self.client.force_login(readonly)
        self.assertEqual(self.client.get(f"/tests/new/client-smsc/{self.smsc.pk}/").status_code, 403)
        t = service.start(self.owner, "client-smsc", self.smsc, "447378195842", "Bank", "x")
        self.assertEqual(self.client.get(f"/tests/{t.pk}/").status_code, 403)
        from tests.base import make_portal
        other = make_portal("Other")
        self.client.force_login(make_login("other", other))
        self.assertEqual(self.client.get(f"/tests/{t.pk}/").status_code, 404)

    def test_tests_are_not_traffic(self):
        service.start(self.owner, "client-smsc", self.smsc, "447378195842", "Bank", "x")
        self.assertEqual(Message.objects.count(), 0)


class CallRunnerScriptTests(SimpleTestCase):
    """The voice switch side (deploy/freeswitch/calltests.sh) with a stand-in for fs_cli."""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, True)
        bin_dir = self.dir / "bin"
        bin_dir.mkdir()
        (bin_dir / "fs_cli").write_text('#!/bin/sh\necho "$@" >> "$CALLTEST_DIR/fs_cli.log"\n'
                                        'case "$*" in *@203.0.113.21*) echo "-ERR USER_BUSY";; '
                                        '*) echo "+OK 1b4e28ba-2fa1-11d2-883f-0016d3cca427";; esac\n')
        (bin_dir / "fs_cli").chmod(0o755)
        env = {**os.environ, "CALLTEST_DIR": str(self.dir / "spool"), "PATH": f"{bin_dir}:{os.environ['PATH']}"}
        self.proc = subprocess.Popen(["sh", str(ROOT / "deploy/freeswitch/calltests.sh")], env=env,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(self.proc.kill)
        wait(lambda: (self.dir / "spool" / "jobs").exists())

    def job(self, id_, **kw):
        fields = {"uuid": "1b4e28ba-2fa1-11d2-883f-0016d3cca427", "number": "447378195842",
                  "caller": "447700900123", "target": "203.0.113.20:5080", "ring": "30", "hold": "5", **kw}
        (self.dir / "spool" / "jobs" / f"{id_}.job").write_text("".join(f"{k}={v}\n" for k, v in fields.items()))
        st = self.dir / "spool" / "state" / f"{id_}.json"
        self.assertTrue(wait(lambda: st.exists() and '"done"' in st.read_text(), 10))
        return json.loads(st.read_text())

    def test_places_the_call_exactly(self):
        st = self.job("a" * 32)
        self.assertTrue(st["result"].startswith("+OK"))
        cmd = (self.dir / "spool" / "fs_cli.log").read_text()
        self.assertIn("originate {origination_uuid=1b4e28ba-2fa1-11d2-883f-0016d3cca427,"
                      "origination_caller_id_number=447700900123,originate_timeout=30,switch_route_test=true}"
                      "sofia/external/447378195842@203.0.113.20:5080 &sleep(5000)", cmd)
        self.assertEqual(self.job("b" * 32, target="203.0.113.21")["result"], "-ERR USER_BUSY")

    def test_bad_values_never_reach_the_switch(self):
        for i, bad in enumerate(({"target": "1.2.3.4|sofia/external/999@evil"}, {"number": "44${api(x)}"},
                                 {"caller": "1,origination_uuid=x"}, {"hold": "5000)&system(x"})):
            st = self.job(f"{i:032x}", **bad)
            self.assertEqual(st["result"], "-ERR INVALID_JOB")
        self.assertFalse((self.dir / "spool" / "fs_cli.log").exists())
