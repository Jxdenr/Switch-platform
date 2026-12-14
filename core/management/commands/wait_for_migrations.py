"""Wait until the database is fully migrated, then exit.

Background services start alongside `web`, which runs the migrations. Without this, a service can
start on new code before the tables it needs exist, crash once and restart (seen on the 14 Dec 2026
deploy: smpp hit `relation "crm_clientsmsc" does not exist`). Each service runs this first:
    sh -c "python manage.py wait_for_migrations && python manage.py smpp_server"
"""
import time

from django.core.management.base import BaseCommand, CommandError
from django.db import connections
from django.db.migrations.executor import MigrationExecutor


def pending():
    conn = connections["default"]
    conn.ensure_connection()
    executor = MigrationExecutor(conn)
    return executor.migration_plan(executor.loader.graph.leaf_nodes())


class Command(BaseCommand):
    help = "Wait until every migration has been applied (the web service applies them)."

    def add_arguments(self, p):
        p.add_argument("--timeout", type=int, default=600, help="Give up after this many seconds.")

    def handle(self, *a, **o):
        end = time.monotonic() + o["timeout"]
        said = False
        while True:
            try:
                left = pending()
            except Exception as e:  # database not up yet
                left, err = None, e
            if left == []:
                return
            if time.monotonic() > end:
                raise CommandError("The database still isn't migrated. Is the web service running?")
            if not said:
                self.stdout.write("Waiting for the database update to finish..."
                                  if left else f"Waiting for the database ({type(err).__name__})...")
                said = True
            connections.close_all()
            time.sleep(2)
