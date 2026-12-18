"""Report PostgreSQL lock blockers for a slow CI test without logging query text."""
import sys
import threading

# The CI runner is serial. Record the test that opened each connection.
_owners = {}
_owner_lock = threading.Lock()
_current_test = "suite setup"


def set_current_test(name):
    global _current_test
    _current_test = name


def record_connection(sender, connection, **kwargs):
    if connection.vendor != "postgresql":
        return
    raw = connection.connection
    pid = raw.info.backend_pid if hasattr(raw, "info") else raw.get_backend_pid()
    with _owner_lock:
        _owners[pid] = (_current_test, threading.current_thread().name)


def connection_owner(pid):
    with _owner_lock:
        return _owners.get(pid, ("unknown", "unknown"))


LOCK_QUERY = """
SELECT w.pid, w.wait_event_type, w.wait_event, md5(w.query),
       b.pid, b.state, md5(b.query)
FROM pg_stat_activity AS w
CROSS JOIN LATERAL unnest(pg_blocking_pids(w.pid)) AS p(pid)
LEFT JOIN pg_stat_activity AS b ON b.pid = p.pid
WHERE w.datname = current_database() AND w.pid <> pg_backend_pid()
"""


def dump_locks(connect, params, stream=None):
    """Use a separate connection. Never print connection parameters or SQL text."""
    stream = stream or sys.__stderr__
    options = dict(params)
    options["connect_timeout"] = 3
    options["autocommit"] = True
    try:
        options["options"] = ((options.get("options") or "") + " -c statement_timeout=3000").strip()
        with connect(**options) as db:
            with db.cursor() as cursor:
                cursor.execute(LOCK_QUERY)
                rows = cursor.fetchall()
        for row in rows:
            print("CI database lock (waiter, wait type, event, query hash, "
                  "blocker, state, query hash):", row,
                  "waiter opened by:", connection_owner(row[0]),
                  "blocker opened by:", connection_owner(row[4]), file=stream, flush=True)
    except Exception as exc:
        print("CI database lock diagnostics unavailable:", type(exc).__name__, file=stream, flush=True)
