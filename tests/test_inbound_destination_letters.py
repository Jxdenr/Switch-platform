"""#378: an inbound SMS to a number with letters must not be matched to a number we hold."""
from decimal import Decimal

from django.core.management import call_command
from django.test import TestCase

from core.models import Country, Currency, PaymentTerms, TimeOfDay
from crm.models import Account, HttpEndpoint, SmppUser
from inventory import services
from inventory.models import BillingGroup, BillingGroupRate, Number
from sms import routing
from tests.base import PortalMixin, make_login, public_dns


class InboundLetters(PortalMixin, TestCase):
    def setUp(self):
        public_dns(self)
        call_command("seed_lookups", verbosity=0)
        terms = PaymentTerms.objects.get(title="30/45")
        self.sup = Account.objects.create(title="Sup", is_supplier=True)
        self.cust = Account.objects.create(title="Cust", is_client=True)
        HttpEndpoint.objects.create(account=self.cust, title="hook", url="https://example.com/hook")
        self.client.force_login(make_login("admin", self.tenant))
        SmppUser.objects.create(account=self.sup, title="b", username="supbind", password="x")
        group = BillingGroup.objects.create(supplier=self.sup, title="UK A",
                                            country=Country.objects.get(name="United Kingdom"),
                                            currency=Currency.objects.get(code="GBP"))
        BillingGroupRate.objects.create(billing_group=group, slot=1, payment_terms=terms,
                                        time_of_day=TimeOfDay.objects.get(title="All Times"),
                                        rate_in=Decimal("0.02"), rate_out=Decimal("0.015"))
        services.add_numbers(group, ["447700900123"])
        ids = list(Number.objects.values_list("pk", flat=True))
        self.client.post("/numbers/bulk/", {"action": "allocate", "confirm": "1", "ids": ids, "client": self.cust.pk,
                                            "payment_terms": terms.pk, "use_for": "both"})

    def send(self, dest):
        return routing.receive(source="447700900001", destination=dest, body="hi", smpp_username="supbind")

    def test_formatted_number_still_reaches_the_client(self):
        m = self.send("+44 7700 900123")
        self.assertEqual(m.client_id, self.cust.pk)

    def test_letters_are_not_ours(self):
        for dest in ("4477009001x23", "tel:447700900123", "44770090012³3"):
            m = self.send(dest)
            self.assertIsNone(m.client_id, dest)
            self.assertNotEqual(m.supplier_code, routing.ACCEPTED["smpp"], dest)
