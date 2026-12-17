"""Recover from a database restart in long-running services.

Django only drops a broken database connection at the start of a web request. Our background services
(SMPP server, router, worker, alerts, statements, AI help) never start a request, so after the database
restarted or dropped them once, every later query failed with "connection already closed" until someone
restarted the service (found 17 Dec 2026 by restarting PostgreSQL under the worker: it never recovered).

Call `heal()` at the top of every loop, in the thread that does the database work. It is cheap: it only
checks a connection after an error, or once it is older than CONN_MAX_AGE.
"""
from asgiref.sync import sync_to_async
from django.db import connections


def heal():
    for conn in connections.all(initialized_only=True):
        if conn.in_atomic_block:
            continue  # inside a transaction (e.g. a test): closing would break it
        conn.close_if_unusable_or_obsolete()


# For asyncio services: runs in the same thread as their other sync_to_async database calls.
aheal = sync_to_async(heal)
