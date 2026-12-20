"""SMPP login limits (password 8, username 15, system type 12) and pushing portal SMSCs to Jasmin."""
from io import StringIO
from unittest import mock

from django.conf import settings
from django.core.management import call_command
from django.test import TestCase

from core import tenancy
from crm.models import Account, Smsc, SmppUser
from tests.base import PortalMixin, make_login
from wholesale.models import VendorBind

SMSC = {"title": "Core", "ip": "10.0.0.1", "port": 2775, "username": "core", "password": "abcdefgh",
        "transceiver": "on", "src_ton": "", "dst_ton": "", "enabled": "on"}


class SmppLimitTests(PortalMixin, TestCase):
    def setUp(self):
        call_command("seed_lookups", verbosity=0)
        self.client.force_login(make_login("owner", self.tenant))
        self.acc = Account.objects.create(title="Acme", is_supplier=True, is_client=True)

    def post(self, kind, data):
        return self.client.post(f"/accounts/{self.acc.pk}/{kind}/new/", data)

    def test_nine_character_password_is_refused_everywhere(self):
        forms = {
            "smsc": dict(SMSC, password="abcdefghi"),
            "smpp-user": {"title": "U", "role": "supplier", "username": "acme1", "password": "abcdefghi",
                          "enabled": "on"},
            "vendor-bind": {"title": "V", "host": "h", "port": 2775, "username": "u", "password": "abcdefghi",
                            "bind_mode": "trx", "tps": 10, "window": 10, "enabled": "on"},
        }
        for kind, data in forms.items():
            r = self.post(kind, data)
            self.assertEqual(r.status_code, 200, kind)
            self.assertContains(r, "SMPP allows a password of 8 characters at most")
        self.assertFalse(Smsc.objects.exists() or SmppUser.objects.exists() or VendorBind.objects.exists())

    def test_eight_character_password_saves(self):
        self.assertEqual(self.post("smsc", SMSC).status_code, 302)
        self.assertEqual(Smsc.objects.get().password, "abcdefgh")

    def test_long_username_and_system_type_are_refused(self):
        r = self.post("smsc", dict(SMSC, username="a" * 16, system_type="b" * 13))
        self.assertContains(r, "SMPP allows a username of 15 characters at most")
        self.assertContains(r, "SMPP allows a system type of 12 characters at most")

    def test_form_explains_limits_without_truncating_input(self):
        for kind in ("smsc", "smpp-user", "vendor-bind"):
            r = self.client.get(f"/accounts/{self.acc.pk}/{kind}/new/")
            self.assertContains(r, "8 characters at most")
            for name in ("password", "username", "system_type"):
                field = r.context["form"].fields[name]
                self.assertIsNone(field.max_length)
                self.assertNotIn("maxlength", field.widget.attrs)


class FakeJCli:
    """Stands in for Jasmin's console: keeps connectors in a dict and records every command."""
    connectors = {}
    log = []

    def __init__(self, *a, **kw):
        pass

    def run(self, line):
        FakeJCli.log.append(line)
        if line == "smppccm -l":
            rows = "".join(f"#{cid}  started {st}  1  0\r\n" for cid, st in sorted(self.connectors.items()))
            return "#Connector id  Service Status Session  Starts Stops\r\n" + rows
        if line.startswith("smppccm -r "):
            self.connectors.pop(line.split()[-1], None)
        return ""

    def block(self, opener, fields):
        FakeJCli.log.append((opener, dict(fields)))
        if opener.startswith("smppccm"):
            self.connectors.setdefault(fields.get("cid") or opener.split()[-1], "BOUND_TRX")
        return ""

    def close(self):
        pass


@mock.patch("sms.management.commands.sync_jasmin.JCli", FakeJCli)
class SmscPushTests(PortalMixin, TestCase):
    def setUp(self):
        FakeJCli.connectors, FakeJCli.log = {}, []
        self.client.force_login(make_login("owner", self.tenant))
        self.acc = Account.objects.create(title="Core", is_supplier=True)

    def tick(self):
        """One run of the every-minute background job."""
        FakeJCli.log = []
        with tenancy.all_tenants():
            call_command("sync_jasmin", "--status", stdout=StringIO(), stderr=StringIO())

    def pushes(self):
        return [e for e in FakeJCli.log if isinstance(e, tuple) and e[0].startswith("smppccm")]

    def test_new_smsc_is_pushed_by_the_background_job_and_then_shows_bound(self):
        self.client.post(f"/accounts/{self.acc.pk}/smsc/new/", SMSC)
        s = Smsc.objects.get()
        self.assertTrue(s.needs_push)
        self.tick()
        self.assertEqual(self.pushes()[0][0], "smppccm -a")
        self.assertEqual(self.pushes()[0][1]["password"], "abcdefgh")
        self.assertIn(f"smppccm -1 {s.connector_id}", FakeJCli.log)
        s.refresh_from_db()
        self.assertFalse(s.needs_push)
        self.assertTrue(s.bound)

    def test_nothing_is_pushed_when_nothing_changed(self):
        self.client.post(f"/accounts/{self.acc.pk}/smsc/new/", SMSC)
        self.tick()
        self.tick()
        self.assertEqual(self.pushes(), [])
        self.assertNotIn("persist", FakeJCli.log)

    def test_edit_is_pushed_as_an_update(self):
        self.client.post(f"/accounts/{self.acc.pk}/smsc/new/", SMSC)
        self.tick()
        s = Smsc.objects.get()
        self.client.post(f"/accounts/{self.acc.pk}/smsc/{s.pk}/", dict(SMSC, password="newpass1"))
        self.tick()
        self.assertEqual(self.pushes(), [(f"smppccm -u {s.connector_id}", mock.ANY)])
        self.assertEqual(self.pushes()[0][1]["password"], "newpass1")

    def test_disabling_stops_the_connector(self):
        self.client.post(f"/accounts/{self.acc.pk}/smsc/new/", SMSC)
        self.tick()
        s = Smsc.objects.get()
        data = dict(SMSC)
        data.pop("enabled")
        self.client.post(f"/accounts/{self.acc.pk}/smsc/{s.pk}/", data)
        self.tick()
        self.assertIn(f"smppccm -0 {s.connector_id}", FakeJCli.log)

    def test_deleted_smsc_is_removed_from_jasmin(self):
        self.client.post(f"/accounts/{self.acc.pk}/smsc/new/", SMSC)
        self.tick()
        s = Smsc.objects.get()
        self.client.post(f"/accounts/{self.acc.pk}/smsc/{s.pk}/delete/")
        self.assertFalse(Smsc.objects.exists())
        self.tick()
        self.assertIn(f"smppccm -r {s.connector_id}", FakeJCli.log)
        self.assertEqual(FakeJCli.connectors, {})

    def test_status_matches_exact_connector_ids(self):
        """smsc1 must not borrow smsc12's BOUND status."""
        from sms.management.commands.sync_jasmin import Command, connectors
        a = Smsc.objects.create(account=self.acc, title="A", ip="1.1.1.1", username="a", password="a")
        FakeJCli.connectors = {a.connector_id: "DISCONNECTED", a.connector_id + "2": "BOUND_TRX"}
        self.assertEqual(set(connectors(FakeJCli().run("smppccm -l"))), set(FakeJCli.connectors))
        with tenancy.all_tenants():
            Command(stdout=StringIO()).refresh_status(FakeJCli())
        a.refresh_from_db()
        self.assertFalse(a.bound)

    def test_refused_push_is_retried_next_time(self):
        self.client.post(f"/accounts/{self.acc.pk}/smsc/new/", SMSC)
        real = FakeJCli.block
        with mock.patch.object(FakeJCli, "block", lambda self, o, f: "Error: Unknown SMPPClientConfig key"
                               if o.startswith("smppccm") else real(self, o, f)):
            self.tick()
        self.assertTrue(Smsc.objects.get().needs_push)
        self.tick()
        self.assertFalse(Smsc.objects.get().needs_push)


class JasminMoConnectorTests(TestCase):
    """Inbound SMS from binds we make reach us through Jasmin's switchapp HTTP connector (live, Dec 2026:
    the old URL http://web:8000/... was refused every minute, so no bind we make ever got pushed)."""

    # Jasmin 0.11's own check (jasmin/routing/jasminApi.py, HttpConnector.__init__).
    JASMIN_URL = __import__("re").compile(
        r'^(?:http)s?://'
        r'(?:(?:[A-Z0-9](?:[A-Z0-9-]{0,61}[A-Z0-9])?\.)+(?:[A-Z]{2,6}\.?|[A-Z0-9-]{2,}\.?)|'
        r'localhost|'
        r'\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}|'
        r'\[?[A-F0-9]*:[A-F0-9:]+\]?)'
        r'(?::\d+)?'
        r'(?:/?|[/?]\S+)$', __import__("re").IGNORECASE)

    def test_callback_url_is_one_jasmin_accepts(self):
        from sms.management.commands.sync_jasmin import Command
        url = Command().ingest_url()
        self.assertTrue(self.JASMIN_URL.match(url), url)
        self.assertFalse(self.JASMIN_URL.match("http://web:8000/ingest/jasmin/?token=x"))

    def test_old_web_setting_is_rewritten_to_the_alias(self):
        import re
        from django.conf import settings
        self.assertIn("switchapp.internal", settings.JASMIN_MO_CALLBACK_URL)
        self.assertIn("switchapp.internal", settings.ALLOWED_HOSTS)
        fixed = re.sub(r"^(https?://)web(?=[:/])", r"\1switchapp.internal", "http://web:8000/ingest/jasmin/")
        self.assertEqual(fixed, "http://switchapp.internal:8000/ingest/jasmin/")

    def test_ingest_answers_on_the_alias_host(self):
        from django.conf import settings
        r = self.client.post(f"/ingest/jasmin/?token={settings.INGEST_TOKEN}",
                             {"from": "447700900123", "to": "999", "content": "hi"}, HTTP_HOST="switchapp.internal:8000")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.content, b"ACK/Jasmin")


@mock.patch("sms.management.commands.sync_jasmin.JCli", FakeJCli)
class RefusedMoConnectorTests(PortalMixin, TestCase):
    def setUp(self):
        FakeJCli.connectors, FakeJCli.log = {}, []
        self.acc = Account.objects.create(title="Febo", is_supplier=True)
        self.smsc = Smsc.objects.create(account=self.acc, title="F", ip="10.0.0.9", username="u", password="p")

    def test_no_bind_is_pushed_when_jasmin_refuses_the_http_connector(self):
        """Pushing on would type the bind's fields into Jasmin's still-open HTTP connector session."""
        from django.core.management.base import CommandError
        real = FakeJCli.block
        with mock.patch.object(FakeJCli, "block", lambda self, o, f: "Error: HttpConnector url syntax is invalid"
                               if o.startswith("httpccm") else real(self, o, f)):
            with tenancy.all_tenants(), self.assertRaises(CommandError):
                call_command("sync_jasmin", "--status", stdout=StringIO(), stderr=StringIO())
        self.assertFalse([e for e in FakeJCli.log if isinstance(e, tuple) and e[0].startswith("smppccm")])
        self.assertIn("smppccm -l", FakeJCli.log)  # bind status still refreshed
        self.smsc.refresh_from_db()
        self.assertTrue(self.smsc.needs_push)


class JCliBlockTests(TestCase):
    def test_refused_block_is_abandoned(self):
        from sms.jcli import JCli
        j = JCli.__new__(JCli)
        sent = []
        j.run = lambda line: (sent.append(line), "Error: HttpConnector url syntax is invalid" if line == "ok" else "")[1]
        j.block("httpccm -a", {"cid": "switchapp"})
        self.assertEqual(sent[-1], "ko")
        sent.clear()
        j.run = lambda line: (sent.append(line), "Successfully added" if line == "ok" else "")[1]
        j.block("httpccm -a", {"cid": "switchapp"})
        self.assertEqual(sent[-1], "ok")


class InboundConnectorFollowsOurAddress(TestCase):
    """Jasmin can't update an HTTP connector. If our ingest address or INGEST_TOKEN changed, the old
    connector kept posting inbound SMS to the old address (or with the old token, refused): replace it."""

    def test_replaced_when_the_url_changed(self):
        log = []

        class Old(FakeJCli):
            def run(self, line):
                log.append(line)
                if line == "httpccm -l" and "httpccm -r switchapp" not in log:
                    return "#switchapp  HttpConnector  POST  http://old.internal:8000/ingest/jasmin/?token=old\r\n"
                if line == "morouter -l":
                    return "#0  DefaultRoute  http(switchapp)\r\n"
                return super().run(line)

            def block(self, opener, fields):
                log.append((opener, dict(fields)))
                return ""
        with mock.patch("sms.management.commands.sync_jasmin.JCli", Old), tenancy.all_tenants():
            call_command("sync_jasmin", stdout=StringIO(), stderr=StringIO())
        self.assertIn("httpccm -r switchapp", log)
        added = [f for o, f in (x for x in log if isinstance(x, tuple)) if o == "httpccm -a"]
        self.assertEqual(len(added), 1)
        self.assertIn(settings.INGEST_TOKEN, added[0]["url"])
