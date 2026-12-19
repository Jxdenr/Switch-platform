"""Tests for CI lock diagnostics. No database is needed."""
import io
import unittest
from unittest import mock

from tests.ci_db_locks import (LOCK_QUERY, connection_last_user, connection_owner, dump_locks,
                               record_connection, set_current_test, track_execute)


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

    def test_records_connection_origin_without_sql(self):
        connection = mock.Mock(vendor="postgresql", execute_wrappers=[])
        connection.connection.info.backend_pid = -12345
        set_current_test("tests.synthetic.Test.test_case")
        try:
            record_connection(None, connection)
            self.assertEqual(connection_owner(-12345)[0], "tests.synthetic.Test.test_case")
        finally:
            set_current_test("suite setup")

    def test_dump_includes_connection_origins(self):
        connect = mock.MagicMock()
        cursor = connect.return_value.__enter__.return_value.cursor.return_value.__enter__.return_value
        connection = mock.Mock(vendor="postgresql", execute_wrappers=[])
        connection.connection.info.backend_pid = -12345
        set_current_test("tests.synthetic.Test.test_case")
        try:
            record_connection(None, connection)
        finally:
            set_current_test("suite setup")
        cursor.fetchall.return_value = [(98765, "Lock", "relation", "abc", -12345, "idle", "def")]
        stream = io.StringIO()
        dump_locks(connect, {}, stream)
        self.assertIn("tests.synthetic.Test.test_case", stream.getvalue())

    def test_last_use_updates_without_changing_execution(self):
        connection = mock.Mock(vendor="postgresql", execute_wrappers=[])
        connection.connection.info.backend_pid = -12346
        execute = mock.Mock(return_value="result")
        context = {"connection": connection}
        set_current_test("opening test")
        try:
            record_connection(None, connection)
            set_current_test("later test")
            self.assertEqual(track_execute(execute, "SELECT %s", [1], False, context), "result")
            execute.assert_called_once_with("SELECT %s", [1], False, context)
            self.assertEqual(connection_owner(-12346)[0], "opening test")
            self.assertEqual(connection_last_user(-12346)[0], "later test")
            self.assertEqual(connection.execute_wrappers, [track_execute])
        finally:
            set_current_test("suite setup")

    def test_activity_includes_unblocked_backends_without_sql_text(self):
        self.assertIn("LEFT JOIN LATERAL", LOCK_QUERY)
        self.assertIn("w.query_start", LOCK_QUERY)
        self.assertIn("md5(w.query)", LOCK_QUERY)
        self.assertIn("'active'", LOCK_QUERY)
        connect = mock.MagicMock()
        cursor = connect.return_value.__enter__.return_value.cursor.return_value.__enter__.return_value
        cursor.fetchall.return_value = [(12, "IO", "DataFileRead", "abc", None, None, None, "active", 90)]
        stream = io.StringIO()
        dump_locks(connect, {}, stream)
        self.assertIn("DataFileRead", stream.getvalue())
        self.assertIn("90", stream.getvalue())
