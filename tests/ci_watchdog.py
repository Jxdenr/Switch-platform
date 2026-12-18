"""CI-only hard watchdog for test methods and suite setup.

A timeout dumps all Python thread stacks and terminates the test process.
The CI job owns its disposable database, so a hung process cannot hold the job open.
"""
import faulthandler
import sys
import unittest

TEST_SECONDS = 180
IDLE_SECONDS = 600


def arm_test(seconds=TEST_SECONDS):
    faulthandler.dump_traceback_later(seconds, file=sys.__stderr__, exit=True)


def arm_idle():
    # Covers discovery, class fixtures and teardown outside individual test methods.
    faulthandler.dump_traceback_later(IDLE_SECONDS, file=sys.__stderr__, exit=True)


def cancel():
    faulthandler.cancel_dump_traceback_later()


class CIWatchdogResult(unittest.TextTestResult):
    def startTest(self, test):
        super().startTest(test)
        arm_test()

    def stopTest(self, test):
        try:
            super().stopTest(test)
        finally:
            arm_idle()
