"""Check a carrier's connections right after adding them (safe on live: reads only, sends nothing).

    docker compose exec -T web python manage.py check_connection Febo        # by account name (part of it)
    docker compose exec -T web python manage.py check_connection --account 14
    docker compose exec -T web python manage.py check_connection --all        # every account with a connection

Prints each connection with OK / WARN / FAIL lines, and the lesson (docs/connection-lessons.md) behind
each check. Exits non-zero if anything FAILs.
"""
from django.core.management.base import BaseCommand, CommandError

from core.connection_check import FAIL, OK, WARN, check_account

MARK = {OK: "OK  ", WARN: "WARN", FAIL: "FAIL"}


class Command(BaseCommand):
    help = "Check one carrier's connections (SMPP both ways, HTTP both ways, wholesale route binds, SIP)."

    def add_arguments(self, p):
        p.add_argument("name", nargs="?", help="Part of the account's name.")
        p.add_argument("--account", type=int, help="Account id.")
        p.add_argument("--all", action="store_true", help="Every account that has a connection.")

    def handle(self, *a, **o):
        from crm.models import Account  # platform-level tool: looks across portals on purpose (unscoped)
        qs = Account.unscoped.select_related("tenant").order_by("tenant__name", "title")
        if o["account"]:
            accounts = list(qs.filter(pk=o["account"]))
        elif o["name"]:
            accounts = list(qs.filter(title__icontains=o["name"]))
        elif o["all"]:
            accounts = list(qs)
        else:
            raise CommandError("Give an account name, --account <id> or --all.")
        if not accounts:
            raise CommandError("No account matches.")
        fails = 0
        shown = 0
        for acc in accounts:
            found = check_account(acc)
            if not found:
                if not o["all"]:
                    self.stdout.write(f"{acc} ({acc.tenant.name}): no connections set up yet.")
                continue
            shown += 1
            self.stdout.write(self.style.MIGRATE_HEADING(f"\n{acc.title}  (portal {acc.tenant.name}, account {acc.pk})"))
            for kind, obj, findings in found:
                self.stdout.write(f"  {kind}: {getattr(obj, 'title', obj)}")
                for level, text, lesson in findings:
                    fails += level == FAIL
                    style = {OK: self.style.SUCCESS, WARN: self.style.WARNING, FAIL: self.style.ERROR}[level]
                    self.stdout.write(style(f"    {MARK[level]} {text}") + (f"  [lesson {lesson}]" if lesson else ""))
        if fails:
            raise CommandError(f"{fails} problem(s) to fix before this carrier can work.")
        self.stdout.write(self.style.SUCCESS(f"\nNo blocking problems ({shown} account(s) checked)."))
