"""CI-only hard watchdog for test methods and suite setup.

A timeout dumps all Python thread stacks and terminates the test process.
The CI job owns its disposable database, so a hung process cannot hold the job open.
"""
import faulthandler
import sys
import threading
import unittest

TEST_SECONDS = 180
IDLE_SECONDS = 600
LOCK_DUMP_SECONDS = 90
_lock_timer = None


def _cancel_lock_dump():
    global _lock_timer
    if _lock_timer is not None:
        _lock_timer.cancel()
        _lock_timer = None


def _arm_lock_dump(seconds):
    global _lock_timer
    _cancel_lock_dump()
    if seconds <= LOCK_DUMP_SECONDS:
        return
    from django.db import connections
    db = connections["default"]
    if db.vendor != "postgresql":
        return
    from .ci_db_locks import dump_locks
    # Snapshot settings in the test thread, after Django switches to the test database.
    params = db.get_connection_params()
    _lock_timer = threading.Timer(LOCK_DUMP_SECONDS, dump_locks, args=(db.Database.connect, params))
    _lock_timer.daemon = True
    _lock_timer.start()


def arm_test(seconds=TEST_SECONDS):
    _arm_lock_dump(seconds)
    faulthandler.dump_traceback_later(seconds, file=sys.__stderr__, exit=True)


def arm_idle():
    _cancel_lock_dump()
    # Covers discovery, class fixtures and teardown outside individual test methods.
    faulthandler.dump_traceback_later(IDLE_SECONDS, file=sys.__stderr__, exit=True)


def cancel():
    from django.db.backends.signals import connection_created
    connection_created.disconnect(dispatch_uid="ci-lock-owner")
    _cancel_lock_dump()
    faulthandler.cancel_dump_traceback_later()


class CIWatchdogResult(unittest.TextTestResult):
    def startTest(self, test):
        from django.db import connections
        from django.db.backends.signals import connection_created
        from .ci_db_locks import attach_tracker, record_connection, set_current_test

        connection_created.connect(record_connection, dispatch_uid="ci-lock-owner", weak=False)
        set_current_test(test.id())
        for connection in connections.all(initialized_only=True):
            attach_tracker(connection)
        super().startTest(test)
        arm_test()

    def stopTest(self, test):
        try:
            super().stopTest(test)
        finally:
            from .ci_db_locks import set_current_test
            set_current_test("suite setup or teardown")
            arm_idle()
