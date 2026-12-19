"""scripts/deploy.sh --live refuses a commit that hasn't passed the pretend-carrier check on the test copy
(scripts/preflight.sh writes ~/preflight-passed.log), unless --skip-preflight gives a reason.
Runs the real script in a throwaway git checkout; it stops before touching Docker in every case here."""
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from django.test import SimpleTestCase

REPO = Path(__file__).resolve().parent.parent
PAST_GATE = "Production database is down"  # the backup step: our fake docker has no database


def git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


class LiveDeployNeedsPreflight(SimpleTestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.home = self.tmp / "home"
        self.home.mkdir()
        origin, self.live = self.tmp / "origin", self.tmp / "live"
        origin.mkdir()
        git(origin, "init", "-q", "-b", "main")
        git(origin, "config", "user.email", "t@example.test")
        git(origin, "config", "user.name", "t")
        (origin / "scripts").mkdir()
        shutil.copy(REPO / "scripts" / "deploy.sh", origin / "scripts" / "deploy.sh")
        (origin / ".gitignore").write_text(".env\n")
        git(origin, "add", ".")
        git(origin, "commit", "-qm", "first")
        self.commit = git(origin, "rev-parse", "HEAD")
        git(self.tmp, "clone", "-q", str(origin), str(self.live))
        (self.live / ".env").write_text("APP_ENV=production\n")
        # docker that fails loudly: the gate must stop the script before any of it runs
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        (self.bin / "docker").write_text("#!/bin/sh\necho DOCKER-RAN \"$@\"; exit 99\n")
        (self.bin / "docker").chmod(0o755)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def deploy(self, *args):
        env = {**os.environ, "HOME": str(self.home), "PATH": f"{self.bin}:{os.environ['PATH']}"}
        return subprocess.run(["bash", "scripts/deploy.sh", "--live", self.commit[:7], *args], cwd=self.live,
                              env=env, capture_output=True, text=True, timeout=60)

    def test_refused_without_a_passed_check(self):
        r = self.deploy()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("hasn't passed the pretend-carrier check", r.stdout)
        self.assertNotIn(PAST_GATE, r.stdout)

    def test_a_failed_or_other_commit_does_not_count(self):
        (self.home / "preflight-passed.log").write_text(
            f"2026-12-19T07:00:00Z {'0' * 40} passed staging 99 checks.\n")
        (self.home / "preflight-failed.log").write_text(f"2026-12-19T07:00:00Z {self.commit} FAILED staging\n")
        self.assertEqual(self.deploy().returncode, 1)

    def test_allowed_once_the_check_passed_for_this_commit(self):
        (self.home / "preflight-passed.log").write_text(
            f"2026-12-19T07:00:00Z {self.commit} passed staging 99 checks.\n")
        r = self.deploy()
        self.assertIn("Pretend-carrier check passed", r.stdout)
        self.assertIn(PAST_GATE, r.stdout)  # went on to the deploy itself (backup step)

    def test_emergency_override_needs_a_reason_and_is_logged(self):
        r = self.deploy("--skip-preflight")
        self.assertEqual(r.returncode, 1)
        self.assertIn("Say why", r.stdout)
        r = self.deploy("--skip-preflight", "live down, fix can't wait")
        self.assertIn("WITHOUT a passed pretend-carrier check", r.stdout)
        self.assertIn(PAST_GATE, r.stdout)
        self.assertIn("SKIPPED PREFLIGHT", (self.home / "deploys.log").read_text())
        self.assertIn("live down, fix can't wait", (self.home / "deploys.log").read_text())

    def test_rollback_to_an_older_commit_is_exempt(self):
        origin = self.tmp / "origin"
        (origin / "x.txt").write_text("second\n")
        git(origin, "add", ".")
        git(origin, "commit", "-qm", "second")
        git(self.live, "pull", "-q")
        env = {**os.environ, "HOME": str(self.home), "PATH": f"{self.bin}:{os.environ['PATH']}"}
        r = subprocess.run(["bash", "scripts/deploy.sh", "--live", "--rollback", self.commit[:7]], cwd=self.live,
                           env=env, capture_output=True, text=True, timeout=60)
        self.assertNotIn("hasn't passed", r.stdout)
        self.assertIn(PAST_GATE, r.stdout)
