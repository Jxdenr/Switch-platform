"""Numbers Clients and wholesale routes (carriers) are kept apart: least-cost routing, for SMS and for calls to
any number, only ever picks a Client set up as a wholesale route. A numbers Client only gets traffic for the
numbers we give them."""
from decimal import Decimal

from django.core.management import call_command
from django.test import TestCase

from core.models import Country
from crm.models import Account, TerminationIp
from inventory import ratecards as rc
from tests.base import PortalMixin, make_login
from tests.test_voice_onward import UK_MOBILE, card
from voice import onward
from wholesale import engine
from wholesale.models import BuyRate, Customer, Vendor, VendorBind


class ClientKindTests(PortalMixin, TestCase):
    def setUp(self):
        call_command("seed_lookups", verbosity=0)
        self.uk = Country.objects.get(name="United Kingdom")

    def test_new_client_is_a_numbers_client(self):
        self.assertEqual(Account.objects.create(title="Taxi app", is_client=True).client_kind, Account.NUMBERS)

    def test_numbers_client_never_gets_carried_on_calls(self):
        sup = Account.objects.create(title="Sup", is_supplier=True, voice_onward=True)
        card(sup, rc.IN, self.uk, "0.0100")
        acc = Account.objects.create(title="Numbers only", is_client=True, voice_termination=True)
        card(acc, rc.OUT, self.uk, "0.0010")
        TerminationIp.objects.create(account=acc, title="main", ip="198.51.100.9")
        self.assertEqual(onward.plan(sup, UK_MOBILE).legs, [])
        Account.objects.filter(pk=acc.pk).update(client_kind=Account.ROUTE)
        self.assertEqual([leg.client_id for leg in onward.plan(sup, UK_MOBILE).legs], [acc.pk])

    def test_numbers_client_never_picked_for_sms_routes(self):
        cust_acc = Account.objects.create(title="Sender", is_supplier=True)
        cust = Customer.objects.create(account=cust_acc, allow_loss=True)
        acc = Account.objects.create(title="Route", is_client=True)
        Vendor.objects.create(account=acc)
        acc.refresh_from_db()
        self.assertEqual(acc.client_kind, Account.ROUTE)  # setting up an SMS route makes it a carrier
        VendorBind.objects.create(account=acc, title="b", host="127.0.0.1", port=2775, username="x", password="y")
        BuyRate.objects.create(account=acc, country=self.uk, rate=Decimal("0.001"))
        self.assertEqual([c.vendor_id for c in engine.candidates(cust, self.uk, None, Decimal("0.01"))], [acc.pk])
        Account.objects.filter(pk=acc.pk).update(client_kind=Account.NUMBERS)
        self.assertEqual(engine.candidates(cust, self.uk, None, Decimal("0.01")), [])

    def test_form_refuses_calls_to_any_number_on_a_numbers_client(self):
        self.client.force_login(make_login("own", self.tenant))
        acc = Account.objects.create(title="Taxi app", is_client=True)
        r = self.client.post(f"/accounts/{acc.pk}/edit/", {"title": "Taxi app", "is_client": "on",
                                                           "client_kind": "numbers", "voice_termination": "on"})
        self.assertContains(r, "Set &quot;What this Client is for&quot; to Wholesale route or Both first")
        page = self.client.get(f"/accounts/{acc.pk}/edit/").content.decode()
        self.assertIn("Wholesale route (carrier)", page)

    def test_route_given_numbers_becomes_both(self):
        acc = Account.objects.create(title="Carrier", is_client=True, client_kind=Account.ROUTE)
        acc.make_route()
        self.assertEqual(acc.client_kind, Account.ROUTE)
        from inventory import services
        from inventory.models import BillingGroup
        from core.models import Currency
        sup = Account.objects.create(title="Sup", is_supplier=True)
        g = BillingGroup.objects.create(supplier=sup, title="UK", country=self.uk,
                                        currency=Currency.objects.get(code="GBP"))
        services.add_numbers(g, ["447700987111"])
        services.allocate(g.numbers.all(), acc, channels=["sms"])
        acc.refresh_from_db()
        self.assertEqual(acc.client_kind, Account.BOTH)
