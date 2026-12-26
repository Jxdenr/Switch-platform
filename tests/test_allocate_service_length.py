"""Allocation form validates the service label before saving."""
from decimal import Decimal

from django.core.management import call_command
from django.test import TestCase

from core.models import Country, Currency, PaymentTerms, TimeOfDay
from crm.models import Account
from inventory import services
from inventory.models import Allocation, BillingGroup, BillingGroupRate, Number
from tests.base import PortalMixin, make_login


class AllocateServiceLengthTests(PortalMixin, TestCase):
    def setUp(self):
        call_command("seed_lookups", verbosity=0)
        self.client.force_login(make_login("owner", self.tenant))
        supplier = Account.objects.create(title="Example Supplier", is_supplier=True)
        self.client_account = Account.objects.create(title="Example Client", is_client=True)
        self.terms = PaymentTerms.objects.get(title="30/45")
        group = BillingGroup.objects.create(
            supplier=supplier, title="Example voice", routing_type=BillingGroup.VOICE,
            country=Country.objects.get(name="United Kingdom"), currency=Currency.objects.get(code="GBP"),
        )
        BillingGroupRate.objects.create(
            billing_group=group, channel="voice", slot=1, payment_terms=self.terms,
            time_of_day=TimeOfDay.objects.get(title="All Times"),
            rate_in=Decimal("0.02"), rate_out=Decimal("0.01"),
        )
        services.add_numbers(group, ["447700900100"])
        self.number = Number.objects.get(billing_group=group)

    def allocate(self, service):
        return self.client.post("/numbers/bulk/", {
            "action": "allocate", "confirm": "1", "ids": [self.number.pk],
            "client": self.client_account.pk, "payment_terms": self.terms.pk,
            "use_for": "voice", "service": service,
        })

    def test_service_label_must_fit_the_model(self):
        response = self.allocate("x" * 31)
        self.assertEqual(response.status_code, 200)
        self.assertIn("service", response.context["form"].errors)
        self.assertFalse(Allocation.objects.exists())

        response = self.allocate("x" * 30)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(Allocation.objects.get(number=self.number, channel="voice").service, "x" * 30)
