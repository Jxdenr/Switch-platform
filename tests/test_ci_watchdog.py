import subprocess
import sys
import unittest
from unittest.mock import patch

from tests.ci_watchdog import CIWatchdogResult


class WatchdogTests(unittest.TestCase):
    def test_test_lifecycle_arms_and_rearms(self):
        result = CIWatchdogResult(None, True, 0)
        case = unittest.FunctionTestCase(lambda: None)
        with patch("tests.ci_watchdog.arm_test") as test_timer, patch("tests.ci_watchdog.arm_idle") as idle_timer:
            result.startTest(case)
            test_timer.assert_called_once_with()
            result.stopTest(case)
            idle_timer.assert_called_once_with()

    def test_hung_process_dumps_stacks_and_exits(self):
        proc = subprocess.run(
            [sys.executable, "-c",
             "from tests.ci_watchdog import arm_test; import time; arm_test(0.05); time.sleep(10)"],
            capture_output=True, text=True, timeout=5,
        )
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("Timeout", proc.stderr)
        self.assertIn("<module>", proc.stderr)
