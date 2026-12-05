"""Nightly backups: the master admin is warned until backups run and leave the server."""
from pathlib import Path

from django.conf import settings
from django.test import TestCase, override_settings
from django.utils import timezone

from core import monitor
from core.models import ServiceBeat


@override_settings(BACKUPS_EXPECTED=True, BACKUP_REMOTE="")
class BackupWarnings(TestCase):
    def texts(self):
        return [p["text"] for p in monitor.backup_problems(timezone.now())]

    def test_warns_until_the_first_backup(self):
        self.assertIn("No nightly backup", self.texts()[0])

    def test_warns_while_backups_stay_on_the_server(self):
        ServiceBeat.objects.create(name="backups", last_beat=timezone.now(), note="Saved 2M on the server only")
        self.assertIn("only kept on this server", self.texts()[0])
        with override_settings(BACKUP_REMOTE="offsite:switch"):
            self.assertEqual(self.texts(), [])

    def test_a_missed_night_shows_as_not_responding(self):
        ServiceBeat.objects.create(name="backups", last_beat=timezone.now() - timezone.timedelta(hours=30))
        row = next(r for r in monitor.service_rows() if r["name"] == "backups")
        self.assertEqual(row["status"], monitor.DOWN)

    @override_settings(BACKUPS_EXPECTED=False)
    def test_local_copies_are_not_nagged(self):
        self.assertEqual(self.texts(), [])

    def test_backup_service_is_in_compose(self):
        compose = (Path(settings.BASE_DIR) / "docker-compose.yml").read_text()
        self.assertIn("deploy/backup.Dockerfile", compose)
        self.assertIn("/backups", compose)
