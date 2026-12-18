"""Report PostgreSQL lock blockers for a slow CI test without logging query text."""
import sys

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
                  "blocker, state, query hash):", row, file=stream, flush=True)
    except Exception as exc:
        print("CI database lock diagnostics unavailable:", type(exc).__name__, file=stream, flush=True)
