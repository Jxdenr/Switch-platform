"""Report PostgreSQL lock blockers for a slow CI test without logging query text."""
import sys
import threading

# The CI runner is serial. Track both the opening test and the last SQL user.
_owners = {}
_last_users = {}
_owner_lock = threading.Lock()
_current_test = "suite setup"


def set_current_test(name):
    global _current_test
    _current_test = name


def _backend_pid(connection):
    raw = connection.connection
    return raw.info.backend_pid if hasattr(raw, "info") else raw.get_backend_pid()


def track_execute(execute, sql, params, many, context):
    connection = context["connection"]
    pid = _backend_pid(connection)
    with _owner_lock:
        _last_users[pid] = (_current_test, threading.current_thread().name)
    return execute(sql, params, many, context)


def attach_tracker(connection):
    if connection.vendor == "postgresql" and connection.connection is not None:
        if track_execute not in connection.execute_wrappers:
            connection.execute_wrappers.append(track_execute)


def record_connection(sender, connection, **kwargs):
    if connection.vendor != "postgresql":
        return
    pid = _backend_pid(connection)
    with _owner_lock:
        owner = (_current_test, threading.current_thread().name)
        _owners[pid] = owner
        _last_users[pid] = owner
    attach_tracker(connection)


def connection_owner(pid):
    with _owner_lock:
        return _owners.get(pid, ("unknown", "unknown"))


def connection_last_user(pid):
    with _owner_lock:
        return _last_users.get(pid, ("unknown", "unknown"))


LOCK_QUERY = """
SELECT w.pid, w.wait_event_type, w.wait_event, md5(w.query),
       b.pid, b.state, md5(b.query), w.state,
       EXTRACT(EPOCH FROM clock_timestamp() - w.query_start)
FROM pg_stat_activity AS w
LEFT JOIN LATERAL unnest(pg_blocking_pids(w.pid)) AS p(pid) ON true
LEFT JOIN pg_stat_activity AS b ON b.pid = p.pid
WHERE w.datname = current_database() AND w.pid <> pg_backend_pid()
  AND w.state IN ('active', 'idle in transaction', 'idle in transaction (aborted)')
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
            print("CI database activity (pid, wait type, event, query hash, "
                  "blocker, blocker state, blocker query hash, state, query age seconds):", row,
                  "waiter opened by:", connection_owner(row[0]),
                  "blocker opened by:", connection_owner(row[4]),
                  "waiter last used by:", connection_last_user(row[0]),
                  "blocker last used by:", connection_last_user(row[4]), file=stream, flush=True)
    except Exception as exc:
        print("CI database lock diagnostics unavailable:", type(exc).__name__, file=stream, flush=True)
