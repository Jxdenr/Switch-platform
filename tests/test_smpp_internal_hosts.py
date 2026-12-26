import asyncio
from io import StringIO
from unittest.mock import AsyncMock, patch

from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.test import TestCase, override_settings

from core.environment import smpp_host_problem
from crm.models import Account, ClientSmsc
from sms.client_push import ClientLink
from tests.base import PortalMixin
from wholesale.models import VendorBind
from wholesale.router import Link


@override_settings(APP_ENV="production", OUTBOUND_ALLOW_HOSTS=[], VOICE_OWN_IPS=["8.8.4.4"])
class SmppAddresses(PortalMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.account = Account.objects.create(title="Example")

    def binds(self, host):
        return [model(account=self.account, title="Example", host=host, username="example",
                      password="test") for model in (VendorBind, ClientSmsc)]

    def test_save_and_validation(self):
        for host in ("127.0.0.1", "10.0.0.5", "169.254.169.254", "8.8.4.4",
                     "::ffff:127.0.0.1", "224.0.0.1", "240.0.0.1"):
            for bind in self.binds(host):
                with self.assertRaises(ValidationError):
                    bind.clean_fields()
                with self.assertRaises(ValidationError):
                    bind.save()
        for bind in self.binds("8.8.8.8"):
            bind.save()
        with override_settings(OUTBOUND_ALLOW_HOSTS=["carrier.test"]):
            for bind in self.binds("carrier.test"):
                bind.save()

    def test_audit_does_not_modify_local_binds(self):
        with override_settings(APP_ENV="local"):
            self.assertFalse(smpp_host_problem("127.0.0.1"))
            binds = self.binds("127.0.0.1")
            for bind in binds:
                bind.save()
        output = StringIO()
        call_command("check_smpp_addresses", stdout=output)
        for bind in binds:
            self.assertIn(f"{type(bind).__name__} #{bind.pk}", output.getvalue())
            bind.refresh_from_db()
            self.assertEqual(bind.host, "127.0.0.1")

    async def test_dns_checked_again_before_both_connections(self):
        vendor, client = self.binds("carrier.test")
        public = (2, 1, 6, "", ("8.8.8.8", 0))
        private = (2, 1, 6, "", ("127.0.0.1", 0))
        for link in (Link(None, vendor, 0), ClientLink(client)):
            with patch("socket.getaddrinfo", return_value=[public, private]), \
                    patch("asyncio.open_connection", new_callable=AsyncMock) as connect:
                with self.assertRaisesRegex(ConnectionError, "inside our own network"):
                    await link.connect()
                connect.assert_not_called()
            with patch("socket.getaddrinfo", return_value=[public]), \
                    patch("asyncio.open_connection", side_effect=ConnectionError("stop")) as connect:
                with self.assertRaisesRegex(ConnectionError, "stop"):
                    await link.connect()
                connect.assert_awaited_once_with("8.8.8.8", 2775)
