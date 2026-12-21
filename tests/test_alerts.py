"""Bind-down alerts, connection history and the health check address."""
import asyncio
import threading
import time as _time
from datetime import timedelta
from unittest import mock

import smpplib.client
import smpplib.exceptions
from django.contrib.auth.models import User
from django.core import mail
from django.test import TestCase, TransactionTestCase, override_settings
from django.utils import timezone

from core import tenancy, totp
from core.models import Profile
from crm.models import Account, SmppUser, Smsc
from monitor import engine
from monitor.events import changed, prune, record
from core.models import ServiceBeat
from monitor.models import AlertEvent, AlertSettings, BindEvent, Watch
from monitor.notify import webhook_problem
from tests.base import PortalMixin, make_login, make_portal, stop_loop

M = timedelta(minutes=1)
PUBLIC_IP = [(2, 1, 6, "", ("93.184.216.34", 443))]


def beat(name, now=None):
    t = now or timezone.now()
    ServiceBeat.objects.update_or_create(name=name, defaults={"last_beat": t, "started_at": t})


def fresh(now):
    for name in ("smpp", "bindstatus", "router"):
        beat(name, now)


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend", EMAIL_HOST="smtp.test",
                   ALERT_FROM_EMAIL="alerts@switch.test", SITE_URL="https://switch.test")
class EngineTests(PortalMixin, TestCase):
    def setUp(self):
        self.owner = make_login("owner", self.tenant)
        self.acc = Account.objects.create(title="Acme", is_supplier=True)
        self.bind = SmppUser.objects.create(account=self.acc, title="Main", username="acme01", password="pw")
        self.t0 = timezone.now()
        self.admin = User.objects.create_superuser("platform", "jaden@switch.test", "a-long-platform-pass")

    def check(self, minutes, bound=None):
        now = self.t0 + minutes * M
        if bound is not None:
            SmppUser.objects.filter(pk=self.bind.pk).update(bound=bound)
        fresh(now)
        with tenancy.all_tenants():
            return engine.run(now)

    def test_short_drop_sends_nothing_long_drop_alerts_once_then_recovers(self):
        self.assertEqual(self.check(0, True), [])          # first sight: remember only
        self.assertEqual(self.check(1, False), [])         # just dropped
        self.assertEqual(self.check(2, True), [])          # back within the delay: nothing sent
        self.assertEqual(self.check(3, False), [])
        self.assertEqual(self.check(5, False), [])         # 2 minutes down, delay is 3
        [e] = self.check(6, False)
        self.assertEqual(e.kind, AlertEvent.DOWN)
        self.assertIn("acme01", e.label)
        self.assertEqual(self.check(7, False), [])         # no repeats while it stays down
        self.assertEqual(self.check(8, True), [])          # just back: wait one more check
        [e] = self.check(9, True)
        self.assertEqual(e.kind, AlertEvent.UP)
        kinds = [m.subject.split(":")[0] for m in mail.outbox]
        self.assertEqual(kinds, ["Down", "Down", "Back up", "Back up"])  # owner and platform, each time
        self.assertEqual(mail.outbox[0].to, ["owner@example.com"])
        self.assertEqual(mail.outbox[1].to, ["jaden@switch.test"])
        self.assertIn("[Test portal]", mail.outbox[1].subject)
        self.assertIn("https://switch.test/binds/", mail.outbox[0].body)

    def test_back_up_alert_can_be_turned_off(self):
        AlertSettings.objects.create(tenant=self.tenant, send_recovered=False)
        self.check(0, True)
        self.check(1, False)
        self.check(4, False)
        self.check(5, True)
        self.check(6, True)
        self.assertEqual([(m.to, m.subject.split(":")[0]) for m in mail.outbox],
                         [(["owner@example.com"], "Down"), (["jaden@switch.test"], "Down"),
                          (["jaden@switch.test"], "Back up")])

    def test_never_connected_bind_does_not_alert(self):
        self.check(0, False)
        self.assertEqual(self.check(30, False), [])

    def test_portal_delay_setting_is_used(self):
        AlertSettings.objects.create(tenant=self.tenant, down_after=10)
        self.check(0, True)
        self.check(1, False)
        self.assertEqual(self.check(6, False), [])
        self.assertEqual(len(self.check(11, False)), 1)

    def test_flapping_sends_one_alert_then_quiet_until_steady(self):
        self.check(0, True)
        sent = []
        for i in range(1, 7):  # down/up every minute
            sent += self.check(i, i % 2 == 0)
        self.assertEqual([e.kind for e in sent], [AlertEvent.FLAPPING])
        self.assertEqual(self.check(20, True), [])
        [e] = self.check(37, True)
        self.assertEqual(e.kind, AlertEvent.STEADY)

    def test_alerts_off_and_owner_email_off(self):
        AlertSettings.objects.create(tenant=self.tenant, enabled=False)
        cfg = AlertSettings.for_platform()
        cfg.email_owners, cfg.extra_emails = False, "noc@switch.test"
        cfg.save()
        self.check(0, True)
        self.check(1, False)
        [e] = self.check(4, False)
        self.assertEqual([m.to for m in mail.outbox], [["noc@switch.test"]])
        self.assertIn("platform: noc@switch.test", e.sent_to)

    def test_many_binds_one_email_per_audience(self):
        for i in range(3):
            Smsc.objects.create(account=self.acc, title=f"S{i}", ip="10.0.0.1", username=f"u{i}", password="p")
        Smsc.objects.update(bound=True)
        self.check(0, True)
        Smsc.objects.update(bound=False)
        self.check(1, False)
        events = self.check(4, False)
        self.assertEqual(len(events), 4)
        self.assertEqual(len(mail.outbox), 2)
        self.assertTrue(mail.outbox[0].subject.startswith("4 connection alerts"))

    def test_disabled_bind_is_forgotten_quietly(self):
        self.check(0, True)
        self.check(1, False)
        SmppUser.objects.filter(pk=self.bind.pk).update(enabled=False)
        self.assertEqual(self.check(5, False), [])
        self.assertFalse(Watch.objects.filter(key=f"smpp_user:{self.bind.pk}").exists())

    def test_stopped_process_alerts_platform_and_freezes_its_binds(self):
        self.check(0, True)
        # The SMPP server stops reporting; its binds' status can't be trusted.
        SmppUser.objects.filter(pk=self.bind.pk).update(bound=False)  # stale flag: must not alert the portal
        for i in range(1, 12):
            now = self.t0 + i * M
            beat("bindstatus", now)
            beat("router", now)
            with tenancy.all_tenants():
                engine.run(now)
        mail_subjects = [m.subject for m in mail.outbox]
        self.assertEqual(len(mail_subjects), 1, mail_subjects)
        self.assertIn("SMPP server", mail_subjects[0])
        self.assertEqual(AlertEvent.objects.get().tenant_id, None)  # nothing sent to the portal
        self.assertTrue(all(m.to == ["jaden@switch.test"] for m in mail.outbox))

    def test_stuck_queue_alerts_platform_even_while_the_service_beats(self):
        from tests.test_wholesale import fields, world as ws_world
        from wholesale import engine as wengine
        from wholesale.models import OutboundMessage as OM
        ws_world(self)
        msg = wengine.accept(self.cust_acc, fields()).message
        self.assertEqual(self.check(0, True), [])
        OM.objects.filter(pk=msg.pk).update(created_at=self.t0 - 30 * M)  # never picked up, never refused
        self.check(1)
        created = self.check(5)
        self.assertEqual([(e.kind, e.tenant_id) for e in created], [(AlertEvent.DOWN, None)])
        self.assertIn("Outgoing SMS", created[0].label)
        OM.objects.filter(pk=msg.pk).update(status=OM.REJECTED)
        self.check(6)
        self.assertEqual([e.kind for e in self.check(8)], [AlertEvent.UP])

    def test_disk_nearly_full_alerts_platform(self):
        from collections import namedtuple
        du = namedtuple("du", "total used free")
        beat("alerts", self.t0)
        with mock.patch("shutil.disk_usage", return_value=du(100, 95, 5)):
            self.check(0, True)
            beat("alerts", self.t0 + 5 * M)
            created = self.check(5)
        self.assertEqual([(e.kind, e.tenant_id) for e in created], [(AlertEvent.DOWN, None)])
        self.assertIn("disk", created[0].label)

    def test_webhook_gets_one_post(self):
        AlertSettings.objects.create(tenant=self.tenant, webhook_url="https://hooks.example.com/x")
        self.check(0, True)
        self.check(1, False)
        with mock.patch("monitor.notify.socket.getaddrinfo", return_value=PUBLIC_IP), \
                mock.patch("monitor.notify.requests.post") as post:
            post.return_value.status_code = 200
            [e] = self.check(4, False)
        post.assert_called_once()
        payload = post.call_args.kwargs["json"]
        self.assertIn("acme01", payload["text"])
        self.assertEqual(payload["alerts"][0]["type"], "down")
        self.assertIsNone(payload["alerts"][0]["portal"])
        self.assertIn("webhook", e.sent_to)


class WebhookCheckTests(TestCase):
    def test_only_public_https(self):
        self.assertIn("https", webhook_problem("http://hooks.example.com/x"))
        self.assertIn("private", webhook_problem("https://127.0.0.1/x"))
        self.assertIn("private", webhook_problem("https://10.1.2.3/x"))
        with mock.patch("monitor.notify.socket.getaddrinfo", return_value=PUBLIC_IP):
            self.assertIsNone(webhook_problem("https://hooks.example.com/x"))


class HistoryTests(PortalMixin, TestCase):
    def setUp(self):
        self.acc = Account.objects.create(title="Acme", is_supplier=True)
        self.bind = SmppUser.objects.create(account=self.acc, title="Main", username="acme01", password="pw")

    def test_only_changes_are_recorded(self):
        changed("smpp_user", SmppUser, self.bind.pk, True, "Bound as transceiver.", "1.2.3.4")
        changed("smpp_user", SmppUser, self.bind.pk, True, "again")
        changed("smpp_user", SmppUser, self.bind.pk, False, "They sent an unbind.")
        self.assertEqual([(e.event, e.reason) for e in BindEvent.objects.order_by("at", "pk")],
                         [("up", "Bound as transceiver."), ("down", "They sent an unbind.")])
        self.assertEqual(BindEvent.objects.first().tenant_id, self.tenant.pk)

    def test_refused_logins_are_throttled_and_old_rows_pruned(self):
        for _ in range(5):
            record("smpp_user", self.bind, "refused", "Wrong password.", "1.2.3.4")
        record("smpp_user", self.bind, "refused", "IP not allowed.", "1.2.3.5")
        self.assertEqual(BindEvent.objects.count(), 2)
        BindEvent.objects.update(at=timezone.now() - timedelta(days=91))
        self.assertEqual(prune(), 2)

    def test_bind_status_page_shows_only_this_portals_history(self):
        record("smpp_user", self.bind, "down", "Mine dropped.")
        other = make_portal("Other portal")
        with tenancy.use_tenant(other):
            oacc = Account.objects.create(title="Theirs", is_supplier=True)
            ob = SmppUser.objects.create(account=oacc, title="T", username="theirs1", password="pw")
            record("smpp_user", ob, "down", "Theirs dropped.")
        self.client.force_login(make_login("owner", self.tenant))
        r = self.client.get("/binds/")
        self.assertContains(r, "Mine dropped.")
        self.assertNotContains(r, "Theirs dropped.")


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend", EMAIL_HOST="")
class PageTests(PortalMixin, TestCase):
    def setUp(self):
        self.owner = make_login("owner", self.tenant)

    def test_owner_saves_settings_and_sends_test(self):
        self.client.force_login(self.owner)
        r = self.client.get("/settings/alerts/")
        self.assertContains(r, "Email isn't set up on this server yet")
        r = self.client.post("/settings/alerts/", {"action": "save", "enabled": "on", "email_owners": "on",
                                                   "extra_emails": "noc@a.test; bad", "down_after": "5"})
        self.assertContains(r, "t an email address")
        r = self.client.post("/settings/alerts/", {"action": "save", "enabled": "on", "email_owners": "on",
                                                   "extra_emails": "noc@a.test; ops@a.test", "down_after": "5",
                                                   "webhook_url": "http://insecure.test/x"})
        self.assertContains(r, "Use an https:// address")
        self.client.post("/settings/alerts/", {"action": "save", "enabled": "on", "email_owners": "on",
                                               "extra_emails": "noc@a.test; ops@a.test", "down_after": "5"})
        cfg = AlertSettings.objects.get(tenant=self.tenant)
        self.assertEqual((cfg.extra_emails, cfg.down_after), ("noc@a.test, ops@a.test", 5))
        self.client.post("/settings/alerts/", {"action": "test"})
        self.assertEqual(mail.outbox[0].to, ["noc@a.test", "ops@a.test", "owner@example.com"])
        self.assertContains(self.client.get("/settings/alerts/"), "Test alert")

    def test_team_members_cannot_open_it_and_portals_see_only_their_alerts(self):
        AlertEvent.objects.create(tenant=self.tenant, kind="down", label="Mine")
        other = make_portal("Other portal")
        AlertEvent.objects.create(tenant=other, kind="down", label="Not mine")
        AlertEvent.objects.create(tenant=None, kind="down", label="Platform thing")
        self.client.force_login(make_login("member", self.tenant, role=Profile.ROLE_MEMBER))
        self.assertEqual(self.client.get("/settings/alerts/").status_code, 403)
        self.client.force_login(self.owner)
        r = self.client.get("/settings/alerts/")
        self.assertContains(r, "Mine")
        self.assertNotContains(r, "Not mine")
        self.assertNotContains(r, "Platform thing")

    def test_platform_page(self):
        admin = User.objects.create_superuser("platform", "p@example.com", "a-long-platform-pass")
        p = admin.profile
        p.totp_secret, p.totp_enabled = totp.new_secret(), True
        p.save()
        AlertEvent.objects.create(tenant=self.tenant, kind="down", label="Portal bind")
        beat("smpp")
        self.client.force_login(admin)
        r = self.client.get("/platform/alerts/")
        self.assertContains(r, "Portal bind")
        self.assertContains(r, "SMPP server")
        self.client.force_login(self.owner)
        self.assertNotEqual(self.client.get("/platform/alerts/").status_code, 200)


class HealthTests(TestCase):
    def test_ok_then_problem(self):
        r = self.client.get("/health/status/")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["checks"], {"database": "ok"})
        beat("smpp")
        self.assertEqual(self.client.get("/health/status/").json()["checks"]["smpp"], "ok")
        ServiceBeat.objects.update(last_beat=timezone.now() - timedelta(minutes=5))
        r = self.client.get("/health/status/")
        self.assertEqual(r.status_code, 503)
        self.assertEqual(r.json()["checks"]["smpp"], "stopped")


class SmppHistoryTests(PortalMixin, TransactionTestCase):
    """A real SMPP session records connects, drops and refused logins with reasons."""

    def setUp(self):
        self.acc = Account.objects.create(title="Acme", is_supplier=True)
        self.u = SmppUser.objects.create(account=self.acc, title="Main", username="acme01", password="pw1",
                                         ip="127.0.0.1")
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

    def _wait(self, n):
        from django.db import OperationalError
        for _ in range(80):
            _time.sleep(0.1)
            try:  # SQLite in tests: the server thread may hold the table for a moment
                if BindEvent.objects.count() >= n:
                    break
            except OperationalError:
                pass

    def test_history(self):
        c = self._client()
        with self.assertRaises(smpplib.exceptions.PDUError):
            c.bind_transceiver(system_id="acme01", password="nope")
        c.disconnect()
        c = self._client()
        c.bind_transceiver(system_id="acme01", password="pw1")
        c.unbind()
        c.disconnect()
        self._wait(3)
        _time.sleep(0.2)
        rows = [(e.event, e.reason, e.ip) for e in BindEvent.objects.order_by("at", "pk")]
        self.assertEqual(rows[0], ("refused", "Wrong password.", "127.0.0.1"))
        self.assertEqual(rows[1], ("up", "Bound as transceiver.", "127.0.0.1"))
        self.assertEqual(rows[2][0], "down")
        self.assertIn("unbind", rows[2][1])


TOKEN = "123456789:" + "A" * 35  # synthetic token for tests


class TelegramTests(PortalMixin, TestCase):
    """Alerts straight to a Telegram chat through the portal's own bot: no email account needed."""

    def setUp(self):
        self.owner = make_login("owner", self.tenant)
        self.client.force_login(self.owner)

    def save(self, **extra):
        data = {"action": "save", "enabled": "on", "down_after": "3", **extra}
        return self.client.post("/settings/alerts/", data)

    def test_token_is_checked_kept_secret_and_kept_when_left_blank(self):
        self.assertContains(self.save(telegram_bot_token="nope", telegram_chat_id="-100123"), "look like a bot token")
        self.assertContains(self.save(telegram_bot_token=TOKEN, telegram_chat_id="not a chat"), "Use the chat")
        self.save(telegram_bot_token=TOKEN, telegram_chat_id="-1001234567890")
        cfg = AlertSettings.objects.get(tenant=self.tenant)
        self.assertEqual((cfg.telegram_bot_token, cfg.telegram_chat_id), (TOKEN, "-1001234567890"))
        page = self.client.get("/settings/alerts/").content.decode()
        self.assertNotIn(TOKEN, page)
        self.assertIn("Saved (type a new one", page)
        self.save(telegram_bot_token="", telegram_chat_id="@ournoc")
        cfg.refresh_from_db()
        self.assertEqual((cfg.telegram_bot_token, cfg.telegram_chat_id), (TOKEN, "@ournoc"))
        self.save(telegram_bot_token="remove", telegram_chat_id="")
        cfg.refresh_from_db()
        self.assertEqual(cfg.telegram_bot_token, "")

    @override_settings(APP_ENV="production")
    def test_test_alert_goes_to_the_chat(self):
        AlertSettings.objects.create(tenant=self.tenant, email_owners=False, telegram_bot_token=TOKEN,
                                     telegram_chat_id="-100555")
        with mock.patch("monitor.notify.requests.post") as post:
            post.return_value.status_code = 200
            self.client.post("/settings/alerts/", {"action": "test"})
        url = post.call_args.args[0]
        self.assertEqual(url, f"https://api.telegram.org/bot{TOKEN}/sendMessage")
        self.assertEqual(post.call_args.kwargs["json"]["chat_id"], "-100555")
        self.assertIn("Test alert", post.call_args.kwargs["json"]["text"])
        self.assertEqual(AlertEvent.objects.get().sent_to, "Telegram")

    @override_settings(APP_ENV="production")
    def test_wrong_token_is_explained(self):
        AlertSettings.objects.create(tenant=self.tenant, email_owners=False, telegram_bot_token=TOKEN,
                                     telegram_chat_id="-100555")
        with mock.patch("monitor.notify.requests.post") as post:
            post.return_value.status_code = 401
            post.return_value.json.return_value = {"description": "Unauthorized"}
            self.client.post("/settings/alerts/", {"action": "test"})
        self.assertIn("bot token is wrong", AlertEvent.objects.get().error)

    def test_test_copy_never_reaches_telegram(self):
        AlertSettings.objects.create(tenant=self.tenant, email_owners=False, telegram_bot_token=TOKEN,
                                     telegram_chat_id="-100555")
        with mock.patch("monitor.notify.requests.post") as post:
            self.client.post("/settings/alerts/", {"action": "test"})
        post.assert_not_called()
        self.assertIn("Telegram not sent", AlertEvent.objects.get().error)


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend", EMAIL_HOST="smtp.test")
class TrafficAlertTests(PortalMixin, TestCase):
    """Traffic drops and error spikes from Needs attention, alerted only when the portal asks."""

    def setUp(self):
        self.owner = make_login("owner", self.tenant)
        self.item = {"kind": "drop", "href": "/accounts/7/", "title": "MMD (Supplier): SMS stopped",
                     "detail": "0 SMS in the last 24 hours, down 100% on the day before (5,000)."}

    def run_check(self, items, now=None):
        with mock.patch("core.attention._drop_items", return_value=items), \
                mock.patch("core.attention._error_items", return_value=[]):
            return engine.traffic(now=now)

    def test_off_by_default(self):
        AlertSettings.for_tenant(self.tenant)
        self.assertEqual(self.run_check([self.item]), [])

    def test_once_a_day_while_it_lasts_then_again_after_it_clears(self):
        AlertSettings.objects.create(tenant=self.tenant, traffic_alerts=True)
        [e] = self.run_check([self.item])
        self.assertEqual((e.kind, e.label), ("traffic", "MMD (Supplier): SMS stopped"))
        self.assertEqual(mail.outbox[-1].to, ["owner@example.com"])
        self.assertEqual(self.run_check([self.item]), [])  # 15 minutes later: still there, already told
        later = timezone.now() + timedelta(hours=25)
        self.assertEqual(len(self.run_check([self.item], now=later)), 1)  # a day on and still there
        self.assertEqual(self.run_check([], now=later), [])  # cleared
        self.assertEqual(len(self.run_check([self.item], now=later)), 1)  # back again: told again

    def test_setting_on_the_page(self):
        self.client.force_login(self.owner)
        self.assertContains(self.client.get("/settings/alerts/"), "Also alert on traffic drops")
        self.client.post("/settings/alerts/", {"action": "save", "enabled": "on", "down_after": "3",
                                               "traffic_alerts": "on"})
        self.assertTrue(AlertSettings.objects.get(tenant=self.tenant).traffic_alerts)
