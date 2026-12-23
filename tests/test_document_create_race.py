"""Two callers making the same statement/invoice at the same moment get the same document (#348)."""
import threading
from unittest import mock

from django.db import connections
from django.test import TransactionTestCase, override_settings

from crm import statements as st
from crm.models import Document
from tests.base import PortalMixin
from tests.test_statements_binds import setup_world


@override_settings(COMPANY_NAME="Test Co")
class CreateDocumentRace(PortalMixin, TransactionTestCase):
    def setUp(self):
        setup_world(self)
        self.first, self.last = st.month_bounds(None)

    def test_simultaneous_creates_share_one_document(self):
        barrier = threading.Barrier(2, timeout=10)
        real_number = st.doc_number

        def number_then_wait(*a, **k):
            n = real_number(*a, **k)
            barrier.wait()   # both have looked and found nothing before either creates
            return n

        results, errors = [], []

        def make():
            try:
                results.append(st.create_document(self.sup, Document.INVOICE, self.first, self.last).pk)
            except Exception as e:   # noqa: BLE001 - the test reports it
                errors.append(e)
            finally:
                connections.close_all()

        with mock.patch("crm.statements.doc_number", side_effect=number_then_wait):
            threads = [threading.Thread(target=make) for _ in range(2)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(20)
        self.assertFalse(any(t.is_alive() for t in threads))
        self.assertEqual(errors, [])
        self.assertEqual(len(set(results)), 1)
        self.assertEqual(Document.objects.filter(account=self.sup, kind=Document.INVOICE).count(), 1)
