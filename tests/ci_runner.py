"""Serial CI runner for Django's --testrunner option."""
from django.test.runner import DiscoverRunner

from .ci_watchdog import CIWatchdogResult, arm_idle, cancel


class CITestRunner(DiscoverRunner):
    def get_resultclass(self):
        if self.parallel > 1:
            raise ValueError("The CI watchdog requires serial test execution.")
        return CIWatchdogResult

    def run_tests(self, test_labels, **kwargs):
        # Also protect discovery, database setup and teardown outside test methods.
        arm_idle()
        try:
            return super().run_tests(test_labels, **kwargs)
        finally:
            cancel()
