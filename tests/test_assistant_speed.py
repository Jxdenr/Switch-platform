"""Regression checks for parallel reads and compact tool results."""
import json
from threading import Barrier, get_ident
from types import SimpleNamespace
from unittest import mock

from django.test import SimpleTestCase, TransactionTestCase
from django.utils import timezone

from assistant import engine, tools
from core import tenancy
from crm.models import Account
from tests.base import make_login, make_portal


def call(name, pk):
    return SimpleNamespace(name=name, id=pk, input={})


class AssistantSpeedTests(SimpleTestCase):
    def test_reads_run_together_in_order_with_portal_and_timezone(self):
        barrier = Barrier(2)

        def lookup(ctx, name, args):
            barrier.wait(timeout=5)
            return {"tenant": tenancy.current(), "zone": timezone.get_current_timezone_name(),
                    "thread": get_ident(), "name": name}, False

        with tenancy.use_tenant(42), timezone.override("Asia/Jakarta"), mock.patch.object(engine, "run_tool", lookup):
            results = engine.tool_results(None, [call("list_binds", "one"), call("explain_code", "two")])
        self.assertEqual([r["tool_use_id"] for r in results], ["one", "two"])
        bodies = [json.loads(r["content"]) for r in results]
        self.assertEqual([b["name"] for b in bodies], ["list_binds", "explain_code"])
        self.assertEqual({b["tenant"] for b in bodies}, {42})
        self.assertEqual({b["zone"] for b in bodies}, {"Asia/Jakarta"})
        self.assertEqual(len({b["thread"] for b in bodies}), 2)

    def test_changes_and_transactions_remain_sequential(self):
        calls = [call("list_binds", "one"), call("prepare_change", "two")]
        self.assertFalse(engine._can_parallel(calls))
        with mock.patch.object(engine.connections["default"], "in_atomic_block", True):
            self.assertFalse(engine._can_parallel([call("list_binds", "one"), call("explain_code", "two")]))
        with mock.patch.object(engine, "run_tool", return_value=({"ok": True}, False)) as lookup:
            results = engine.tool_results(None, calls)
        self.assertEqual([r["tool_use_id"] for r in results], ["one", "two"])
        self.assertEqual([c.args[1] for c in lookup.call_args_list], ["list_binds", "prepare_change"])

    def test_large_results_remain_valid_and_report_omitted_rows(self):
        source = {"rows": [{"name": "x" * 1000} for _ in range(50)], "total": 50}
        body = engine.tool_body(source)
        result = json.loads(body)
        self.assertLessEqual(len(body), engine.MAX_TOOL_CHARS)
        self.assertEqual(result["total"], 50)
        self.assertEqual(result["_truncated"]["rows"]["total"], 50)
        self.assertEqual(result["_truncated"]["rows"]["shown"], len(result["rows"]))
        self.assertEqual(len(source["rows"]), 50)
        self.assertNotIn("_truncated", source)

    def test_large_single_value_has_a_bounded_preview(self):
        body = engine.tool_body({"text": "\\" * 50000})
        self.assertLessEqual(len(body), engine.MAX_TOOL_CHARS)
        self.assertTrue(json.loads(body)["_truncated"])



class AssistantSpeedIsolationTests(TransactionTestCase):
    def test_parallel_database_reads_stay_in_the_current_portal(self):
        portals = [make_portal("First evaluation portal"), make_portal("Second evaluation portal")]
        owners = []
        for i, portal in enumerate(portals):
            with tenancy.use_tenant(portal):
                owners.append(make_login(f"speed-owner-{i}", portal))
                Account.objects.create(title=f"Supplier {i}", is_supplier=True)

        calls = [call("find_accounts", "one"), call("find_accounts", "two")]
        self.assertTrue(engine._can_parallel(calls))
        for i, portal in enumerate(portals):
            with tenancy.use_tenant(portal):
                results = engine.tool_results(tools.Ctx(owners[i]), calls)
            for result in results:
                self.assertFalse(result.get("is_error", False))
                names = [a["name"] for a in json.loads(result["content"])["accounts"]]
                self.assertEqual(names, [f"Supplier {i}"])
