"""Print the runbook, or write it to docs/RUNBOOK.md (--write) after editing core/runbook.py."""
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand

from core.runbook import markdown

PATH = Path(settings.BASE_DIR) / "docs" / "RUNBOOK.md"


class Command(BaseCommand):
    help = "Print the runbook, or write it to docs/RUNBOOK.md with --write."

    def add_arguments(self, p):
        p.add_argument("--write", action="store_true", help="Write docs/RUNBOOK.md.")

    def handle(self, *a, **o):
        if o["write"]:
            PATH.write_text(markdown())
            self.stdout.write(f"Wrote {PATH}")
        else:
            self.stdout.write(markdown())
