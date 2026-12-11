"""Clear SMS and call records older than each portal keeps them (Portal settings). Runs by itself
once a day inside the statements service; this is for running it by hand.

    manage.py clear_old_records --dry-run
"""
from django.core.management.base import BaseCommand

from core import retention


class Command(BaseCommand):
    help = "Clear SMS and call records older than each portal keeps them."

    def add_arguments(self, p):
        p.add_argument("--dry-run", action="store_true", help="Say what would be cleared, change nothing.")

    def handle(self, *a, **o):
        for name, n in retention.clear_all(o["dry_run"]).items():
            self.stdout.write(f'{name}: {"would clear" if o["dry_run"] else "cleared"} {n} records')
