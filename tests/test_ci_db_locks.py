"""Tests for CI lock diagnostics. No database is needed."""
import io
import unittest
from unittest import mock

from tests.ci_db_locks import LOCK_QUERY, dump_locks


class LockDiagnosticsTests(unittest.TestCase):
    def test_reports_blockers_without_printing_connection_parameters(self):
        connect = mock.MagicMock()
        cursor = connect.return_value.__enter__.return_value.cursor.return_value.__enter__.return_value
        cursor.fetchall.return_value = [(12, "Lock", "relation", "abc", 34, "idle in transaction", "def")]
        stream = io.StringIO()
        dump_locks(connect, {"password": "synthetic-secret", "options": "-c search_path=public"}, stream)
        cursor.execute.assert_called_once_with(LOCK_QUERY)
        self.assertIn("34", stream.getvalue())
        self.assertNotIn("synthetic-secret", stream.getvalue())
        self.assertEqual(connect.call_args.kwargs["connect_timeout"], 3)
        self.assertIn("statement_timeout", connect.call_args.kwargs["options"])

    def test_connection_failure_does_not_print_secrets(self):
        connect = mock.Mock(side_effect=RuntimeError("synthetic-secret"))
        stream = io.StringIO()
        dump_locks(connect, {}, stream)
        self.assertIn("RuntimeError", stream.getvalue())
        self.assertNotIn("synthetic-secret", stream.getvalue())
