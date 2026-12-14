"""Background services wait for the database update before starting (deploy of 14 Dec 2026)."""
from io import StringIO
from unittest import mock

import re
from django.conf import settings
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase

from core.management.commands import wait_for_migrations as w


class WaitTests(TestCase):
    def test_returns_at_once_when_migrated(self):
        call_command("wait_for_migrations", timeout=1, stdout=StringIO())

    def test_waits_until_the_update_is_done(self):
        out = StringIO()
        with mock.patch.object(w, "pending", side_effect=[["0013_clientsmsc"], ["x"], []]), \
                mock.patch.object(w.time, "sleep") as sleep:
            call_command("wait_for_migrations", timeout=60, stdout=out)
        self.assertEqual(sleep.call_count, 2)
        self.assertIn("Waiting for the database update", out.getvalue())

    def test_gives_up_after_the_timeout(self):
        with mock.patch.object(w, "pending", return_value=["x"]), mock.patch.object(w.time, "sleep"):
            with self.assertRaises(CommandError):
                call_command("wait_for_migrations", timeout=0, stdout=StringIO())

    def test_every_django_service_waits_first(self):
        text = (settings.BASE_DIR / "docker-compose.yml").read_text()
        services = re.split(r"^  (\w[\w-]*):\s*$", text.split("\nvolumes:")[0], flags=re.M)[1:]
        commands = {name: re.findall(r"^\s+command:(.*)$", body, re.M) for name, body in zip(services[::2], services[1::2])}
        self.assertIn("smpp", commands)
        for name, cmds in commands.items():
            cmd = " ".join(cmds)
            if "manage.py" in cmd and name != "web":
                self.assertIn("wait_for_migrations", cmd, name)
