"""Master admin: the platform admin sees every portal's health in one place, and the runbook."""
import logging
import re
from datetime import timedelta
from pathlib import Path

from django.conf import settings
from django.contrib.auth.models import User
from django.test import TestCase
from django.utils import timezone

from core import monitor, runbook, tenancy, totp
from core.models import ServiceBeat, SystemEvent
from crm.models import Account, SmppUser, Smsc
from sms.models import Message
from tests.base import make_login, make_portal


class MasterAdmin(TestCase):
    def setUp(self):
        monitor._recent.clear()
        monitor._last_written.clear()
        self.a, self.b = make_portal("Alpha Telecom"), make_portal("Bravo Comms")
        with tenancy.use_tenant(self.a):
            sup = Account.objects.create(title="Alpha Supplier", is_supplier=True)
            cli = Account.objects.create(title="Alpha Client", is_client=True)
            SmppUser.objects.create(account=sup, title="Alpha in", username="alphain", password="sekret1",
                                    bound=True)
            Smsc.objects.create(account=sup, title="Alpha carrier", ip="203.0.113.5", port=2775,
                                username="alphaout", password="hidden99")  # enabled, not bound: down
            Message.objects.create(supplier=sup, client=cli, source="447700900000", destination="447700900001",
                                   body="Your code is 123456", status=Message.FAILED, received_at=timezone.now(),
                                   last_error="HTTP 500 from client")
        with tenancy.use_tenant(self.b):
            sup_b = Account.objects.create(title="Bravo Supplier", is_supplier=True)
            SmppUser.objects.create(account=sup_b, title="Bravo in", username="bravoin", password="pw", bound=True)
        self.owner = make_login("owner-a", self.a)
        self.admin = User.objects.create_superuser("platform", "p@example.com", "a-long-platform-pass")
        p = self.admin.profile
        p.totp_secret, p.totp_enabled = totp.new_secret(), True
        p.save()

    PAGES = ["/platform/", "/platform/portals/", "/platform/binds/", "/platform/errors/", "/platform/runbook/"]

    def test_only_the_platform_admin_can_open_it(self):
        for url in self.PAGES:
            r = self.client.get(url)
            self.assertEqual(r.status_code, 302, url)  # signed out: to the login page
        self.client.force_login(self.owner)
        for url in self.PAGES:
            self.assertEqual(self.client.get(url).status_code, 403, url)
        self.client.force_login(self.admin)
        for url in self.PAGES:
            self.assertEqual(self.client.get(url).status_code, 200, url)

    def test_overview_shows_every_portal_and_what_needs_attention(self):
        self.client.force_login(self.admin)
        r = self.client.get("/platform/")
        html = r.content.decode()
        self.assertIn("Alpha Telecom", html)
        self.assertIn("Bravo Comms", html)
        self.assertIn("Alpha Telecom: 1 bind down.", html)
        self.assertIn("Alpha Telecom: 1 SMS a client", html)
        rows = {p["t"].name: p for p in r.context["portals"]}
        self.assertEqual((rows["Alpha Telecom"]["up"], rows["Alpha Telecom"]["down"]), (1, 1))
        self.assertEqual((rows["Bravo Comms"]["up"], rows["Bravo Comms"]["down"]), (1, 0))
        self.assertEqual(rows["Alpha Telecom"]["failed"], 1)
        self.assertEqual(rows["Alpha Telecom"]["status"], monitor.DOWN)
        # Health only: never message text, numbers, or passwords.
        for secret in ("Your code is 123456", "447700900001", "sekret1", "hidden99"):
            self.assertNotIn(secret, html)
        self.assertContains(r, "1 bind down")  # top bar, across portals

    def test_all_binds_across_portals_without_passwords(self):
        self.client.force_login(self.admin)
        r = self.client.get("/platform/binds/")
        html = r.content.decode()
        for name in ("Alpha in", "Alpha carrier", "Bravo in"):
            self.assertIn(name, html)
        self.assertNotIn("sekret1", html)
        self.assertNotIn("hidden99", html)
        self.assertEqual(r.context["rows"][0]["title"], "Alpha carrier")  # down first
        r = self.client.get("/platform/binds/?state=down")
        self.assertEqual([x["title"] for x in r.context["rows"]], ["Alpha carrier"])
        r = self.client.get(f"/platform/binds/?portal={self.b.pk}")
        self.assertEqual([x["title"] for x in r.context["rows"]], ["Bravo in"])

    def test_errors_page_lists_logged_errors_and_refused_sms(self):
        with tenancy.use_tenant(self.a):
            logging.getLogger("smpp").error("Delivery to alphain failed")
        logging.getLogger("django.request").error("Internal Server Error: /numbers/")
        e = SystemEvent.objects.get(source="smpp")
        self.assertEqual(e.tenant, self.a)
        self.assertTrue(SystemEvent.objects.filter(source="web").exists())
        self.client.force_login(self.admin)
        r = self.client.get("/platform/errors/")
        self.assertContains(r, "Delivery to alphain failed")
        self.assertContains(r, "HTTP 500 from client")
        r = self.client.get(f"/platform/errors/?portal={self.b.pk}")
        self.assertNotContains(r, "Delivery to alphain failed")

    def test_one_fault_cant_flood_the_errors(self):
        for _ in range(20):
            logging.getLogger("wholesale.router").error("Dispatch failed")
        self.assertEqual(SystemEvent.objects.filter(message="Dispatch failed").count(), 1)
        logging.getLogger("wholesale.router").warning("Only a warning")  # below ERROR: not saved
        self.assertFalse(SystemEvent.objects.filter(message="Only a warning").exists())

    def test_services_turn_red_when_they_stop_checking_in(self):
        monitor.started("worker")
        monitor.beat("smpp", force=True)
        ServiceBeat.objects.filter(name="smpp").update(last_beat=timezone.now() - timedelta(minutes=10))
        rows = {s["name"]: s for s in monitor.service_rows()}
        self.assertEqual(rows["worker"]["status"], monitor.OK)
        self.assertEqual(rows["smpp"]["status"], monitor.DOWN)
        self.assertEqual(rows["router"]["status"], monitor.UNKNOWN)
        self.assertTrue(any("SMPP server has not reported" in p["text"] for p in monitor.problems()))

    def test_beats_are_throttled(self):
        monitor.beat("worker")
        first = ServiceBeat.objects.get(name="worker").last_beat
        monitor.beat("worker")  # within 30 seconds: no write
        self.assertEqual(ServiceBeat.objects.get(name="worker").last_beat, first)
        monitor.beat("worker", force=True)
        self.assertGreaterEqual(ServiceBeat.objects.get(name="worker").last_beat, first)

    def test_server_checks_report_database_and_disk(self):
        checks = {c["key"]: c for c in monitor.server_checks()}
        self.assertEqual(checks["database"]["status"], monitor.OK)
        self.assertIn("disk", checks)
        self.assertIn(checks["jasmin"]["status"], (monitor.OK, monitor.DOWN))

    def test_portal_page_shows_its_health(self):
        self.client.force_login(self.admin)
        r = self.client.get(f"/platform/{self.a.pk}/")
        self.assertEqual((r.context["health"]["up"], r.context["health"]["down"]), (1, 1))


class Runbook(TestCase):
    def test_file_copy_matches_the_portal(self):
        path = Path(settings.BASE_DIR) / "docs" / "RUNBOOK.md"
        self.assertEqual(path.read_text(), runbook.markdown(),
                         "docs/RUNBOOK.md is out of date: run `python manage.py runbook --write`")

    def test_every_section_is_on_the_page_and_links_work(self):
        admin = User.objects.create_superuser("platform", "p@example.com", "a-long-platform-pass")
        p = admin.profile
        p.totp_secret, p.totp_enabled = totp.new_secret(), True
        p.save()
        self.client.force_login(admin)
        html = self.client.get("/platform/runbook/").content.decode()
        ids = {s["id"] for s in runbook.SECTIONS}
        for sec in runbook.SECTIONS:
            self.assertIn(f'id="{sec["id"]}"', html)
        # Every "How to fix" link the monitor makes points at a real section.
        for name in ("restart", "server-full", "bind-down", "deliveries", "errors"):
            self.assertIn(name, ids)

    def test_no_secrets_in_the_runbook(self):
        text = runbook.markdown()
        for value in (settings.SECRET_KEY, settings.JASMIN_JCLI_PASSWORD, "BEGIN OPENSSH", "PRIVATE KEY"):
            self.assertNotIn(value, text)
        self.assertIsNone(re.search(r"(?i)password\s*[=:]\s*\S", text))
        self.assertIn("docker compose down -v", text)  # mentioned only as something never to do
        self.assertIn("Never run docker compose down -v", text)
