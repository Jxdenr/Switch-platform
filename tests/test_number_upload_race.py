"""Two uploads adding the same new number at the same moment: one adds it, the other reports it, no crash."""
import threading
from unittest import mock

from django.core.management import call_command
from django.db import connections
from django.test import TransactionTestCase

from core import tenancy
from core.models import Country, Currency
from crm.models import Account
from inventory import services
from inventory.models import BillingGroup, Number
from tests.base import PortalMixin


class AddNumbersRace(PortalMixin, TransactionTestCase):
    def setUp(self):
        call_command("seed_lookups", verbosity=0)
        sup = Account.objects.create(title="Sup", is_supplier=True)
        self.g = BillingGroup.objects.create(supplier=sup, title="UK", routing_type="sms",
                                             country=Country.objects.get(name="United Kingdom"),
                                             currency=Currency.objects.get(code="GBP"))

    def test_simultaneous_uploads_of_the_same_number(self):
        barrier = threading.Barrier(2, timeout=3)
        real = Number.objects.bulk_create

        def wait_then_create(*a, **k):
            # Without a lock both have checked "existing" and "taken" before either inserts. With the lock
            # the second upload can't get here until the first commits, so the first stops waiting after 3 s.
            try:
                barrier.wait()
            except threading.BrokenBarrierError:
                pass
            return real(*a, **k)

        results, errors = [], []

        def upload():
            try:
                with tenancy.use_tenant(self.tenant.pk):
                    results.append(services.add_numbers(self.g, ["447700900777"]))
            except Exception as e:   # noqa: BLE001 - the test reports it
                errors.append(e)
            finally:
                connections.close_all()

        with mock.patch.object(type(Number.objects), "bulk_create", side_effect=wait_then_create, autospec=False):
            threads = [threading.Thread(target=upload) for _ in range(2)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(20)
        self.assertFalse(any(t.is_alive() for t in threads))
        self.assertEqual(errors, [])
        self.assertEqual(Number.objects.filter(number="447700900777").count(), 1)
        self.assertEqual(sorted(len(r.created) for r in results), [0, 1])
