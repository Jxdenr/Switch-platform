"""Run the Router Bot baseline without touching the configured application database."""
from uuid import uuid4

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import connections
from django.test.utils import get_runner

from tests.test_assistant_eval import OPTIONS


class Command(BaseCommand):
    help = "Evaluate Router Bot against synthetic demo data in a disposable test database."

    def add_arguments(self, parser):
        parser.add_argument("--live-api", action="store_true",
                            help="Opt in to real model calls and their API charges. Local copies only.")

    def handle(self, *args, **opts):
        if settings.APP_ENV != "local":
            raise CommandError("Run assistant_eval only on a local copy.")
        db = connections["default"].settings_dict
        if db["HOST"] not in ("", "localhost", "127.0.0.1", "::1"):
            raise CommandError("The evaluation requires a local database.")
        original_name = db["TEST"].get("NAME")
        db["TEST"]["NAME"] = ":memory:" if db["ENGINE"].endswith("sqlite3") else "test_switch_eval_" + uuid4().hex
        report = []
        token = OPTIONS.set({"live": opts["live_api"], "report": report})
        try:
            runner = get_runner(settings)(verbosity=0, interactive=False, keepdb=False)
            failures = runner.run_tests(["tests.test_assistant_eval.AssistantEvaluationTests"])
        finally:
            OPTIONS.reset(token)
            db["TEST"]["NAME"] = original_name
        if failures:
            raise CommandError("Evaluation failed; see the test output.")
        self.stdout.write("| Question | Seconds | API calls | Input tokens | Output tokens | Cache read | Cache write | Expected lookup |")
        self.stdout.write("|---|---:|---:|---:|---:|---:|---:|---|")
        for question, seconds, calls, inp, out, cache_read, cache_write, matched in report:
            self.stdout.write(f"| {question} | {seconds} | {calls} | {inp} | {out} | {cache_read} | {cache_write} | {'yes' if matched else 'no'} |")
        if not opts["live_api"]:
            self.stdout.write("Scripted API timings do not measure model latency.")
