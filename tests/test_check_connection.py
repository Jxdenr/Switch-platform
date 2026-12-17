"""`manage.py check_connection`: the checks we do by hand after adding a carrier (docs/connection-lessons.md)."""
from io import StringIO

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings

from core.connection_check import FAIL, OK, check_account
from crm.models import Account, ClientSmsc, SmppUser, Smsc
from tests.base import PortalMixin


class FakeJasmin:
    def __init__(self, httpccm="#switchapp http", morouter="DefaultRoute", smppccm=""):
        self.out = {"httpccm -l": httpccm, "morouter -l": morouter,
                    "smppccm -l": "#Connector id  Service Status Session\r\n" + smppccm}

    def run(self, line):
        return self.out.get(line, "")

    def close(self):
        pass


def levels(findings):
    return [(lvl, lesson) for lvl, _, lesson in findings]


class CheckConnectionTests(PortalMixin, TestCase):
    def setUp(self):
        call_command("seed_lookups", verbosity=0)
        self.sup = Account.objects.create(title="Febo", is_supplier=True)

    def test_password_over_eight_characters_fails(self):
        SmppUser.objects.create(account=self.sup, title="s", username="febo1", password="123456789")
        (_, _, findings), = check_account(self.sup)
        self.assertIn((FAIL, "3"), levels(findings))

    def test_bind_we_make_with_jasmin_missing_the_inbound_route(self):
        s = Smsc.objects.create(account=self.sup, title="F", ip="185.209.144.11", username="Konekta1", password="pw")
        (_, _, findings), = check_account(self.sup, jcli=FakeJasmin(morouter=""))
        texts = [t for lvl, t, _ in findings if lvl == FAIL]
        self.assertTrue(any("default MO route" in t for t in texts), texts)
        self.assertTrue(any(f"no connector {s.connector_id}" in t for t in texts), texts)

    def test_bind_we_make_all_good(self):
        s = Smsc.objects.create(account=self.sup, title="F", ip="185.209.144.11", username="Konekta1", password="pw")
        Smsc.objects.filter(pk=s.pk).update(needs_push=False)
        jas = FakeJasmin(smppccm=f"#{s.connector_id}  started BOUND_TRX  1  0\r\n")
        (_, _, findings), = check_account(self.sup, jcli=jas)
        self.assertNotIn(FAIL, [lvl for lvl, *_ in findings])
        self.assertTrue(any(lvl == OK and "BOUND_TRX" in t for lvl, t, _ in findings))

    @override_settings(JASMIN_MO_CALLBACK_URL="http://web:8000/ingest/jasmin/")
    def test_inbound_url_without_a_dot_fails(self):
        Smsc.objects.create(account=self.sup, title="F", ip="185.209.144.11", username="Konekta1", password="pw")
        (_, _, findings), = check_account(self.sup, jcli=FakeJasmin())
        self.assertIn((FAIL, "9"), levels(findings))

    def test_client_with_no_numbers_warns(self):
        cli = Account.objects.create(title="Dream", is_client=True)
        ClientSmsc.objects.create(account=cli, title="D", host="192.0.2.1", username="K", password="p")
        (_, _, findings), = check_account(cli)
        self.assertTrue(any("No SMS numbers" in t for _, t, _ in findings))

    def test_command_by_name_and_exit_code(self):
        SmppUser.objects.create(account=self.sup, title="s", username="febo1", password="123456789")
        out = StringIO()
        with self.assertRaises(CommandError):
            call_command("check_connection", "feb", stdout=out)
        self.assertIn("FAIL", out.getvalue())
        self.assertIn("[lesson 3]", out.getvalue())
