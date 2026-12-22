"""deploy.sh refuses live deploys while a freeze is on (#326). Runs the real scripts in a temp folder."""
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from django.test import SimpleTestCase

ROOT = Path(__file__).resolve().parents[1]


class DeployFreeze(SimpleTestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.home, True)
        self.copy = self.home / "switch"
        (self.copy / "scripts").mkdir(parents=True)
        for name in ("deploy.sh", "freeze.sh"):
            shutil.copy(ROOT / "scripts" / name, self.copy / "scripts" / name)
        self.env = {"HOME": str(self.home), "PATH": os.environ["PATH"], "USER": "tester"}

    def run_script(self, name, *args, app_env="production"):
        (self.copy / ".env").write_text(f"APP_ENV={app_env}\n")
        return subprocess.run(["bash", str(self.copy / "scripts" / name), *args], env=self.env,
                              capture_output=True, text=True, timeout=30)

    def log(self):
        path = self.home / "deploys.log"
        return path.read_text() if path.exists() else ""

    def test_live_deploy_refused_while_frozen(self):
        self.run_script("freeze.sh", "on", "Core testing voice")
        r = self.run_script("deploy.sh", "--live", "abc1234")
        self.assertEqual(r.returncode, 1)
        self.assertIn("FROZEN", r.stdout)
        self.assertIn("Core testing voice", r.stdout)
        self.assertFalse((self.home / "backups").exists(), "nothing may run before the freeze check")

    def test_live_rollback_refused_while_frozen(self):
        self.run_script("freeze.sh", "on", "testing")
        r = self.run_script("deploy.sh", "--live", "--rollback", "abc1234")
        self.assertEqual(r.returncode, 1)
        self.assertIn("FROZEN", r.stdout)

    def test_override_needs_a_reason_and_is_logged(self):
        self.run_script("freeze.sh", "on", "testing")
        r = self.run_script("deploy.sh", "--live", "abc1234", "--override-freeze")
        self.assertIn("Say why", r.stdout)
        r = self.run_script("deploy.sh", "--live", "abc1234", "--override-freeze", "calls failing, roll back")
        self.assertNotIn("Live is FROZEN", r.stdout)
        self.assertIn("OVERRIDE FREEZE (testing): calls failing, roll back", self.log())

    def test_test_copy_ignores_the_freeze(self):
        self.run_script("freeze.sh", "on", "testing")
        r = self.run_script("deploy.sh", app_env="staging")
        self.assertNotIn("FROZEN", r.stdout)

    def test_not_frozen_passes_the_check(self):
        r = self.run_script("deploy.sh", "--live", "abc1234")
        self.assertNotIn("FROZEN", r.stdout)

    def test_freeze_on_status_off(self):
        self.assertIn("Say why", self.run_script("freeze.sh", "on").stdout)
        self.run_script("freeze.sh", "on", "Core testing voice")
        self.assertIn("Core testing voice", self.run_script("freeze.sh", "status").stdout)
        self.assertIn("Freeze lifted", self.run_script("freeze.sh", "off").stdout)
        self.assertIn("not frozen", self.run_script("freeze.sh", "status").stdout)
        self.assertIn("FREEZE ON: Core testing voice", self.log())
        self.assertIn("FREEZE OFF", self.log())
