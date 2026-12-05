from django.core.management import call_command
from django.test import TestCase

from core.models import Country
from wholesale.engine import lookup


class CountryListTests(TestCase):
    def setUp(self):
        call_command("seed_lookups", verbosity=0)

    def test_every_country_is_offered(self):
        self.assertGreaterEqual(Country.objects.count(), 240)
        angola = Country.objects.get(name="Angola")
        self.assertEqual((angola.iso2, angola.dial_code, angola.continent), ("AO", "244", "Africa"))

    def test_seed_is_safe_to_rerun(self):
        before = Country.objects.count()
        call_command("seed_lookups", verbosity=0)
        self.assertEqual(Country.objects.count(), before)

    def test_shared_codes_go_to_the_main_country(self):
        self.assertEqual(lookup("447700900123")[0].iso2, "GB")
        self.assertEqual(lookup("12025550123")[0].iso2, "US")
        self.assertEqual(lookup("79161234567")[0].iso2, "RU")
        self.assertEqual(lookup("18765550123")[0].iso2, "JM")
        self.assertEqual(lookup("244923123456")[0].iso2, "AO")

    def test_codes_inside_a_shared_code_go_to_their_own_country(self):
        self.assertEqual(lookup("14165550123")[0].iso2, "CA")  # Toronto
        self.assertEqual(lookup("16045550123")[0].iso2, "CA")  # Vancouver
        self.assertEqual(lookup("12125550123")[0].iso2, "US")  # New York stays US
        self.assertEqual(lookup("18295550123")[0].iso2, "DO")  # Dominican Republic's second code
        self.assertEqual(lookup("19395550123")[0].iso2, "PR")
        self.assertEqual(lookup("16585550123")[0].iso2, "JM")
        self.assertEqual(lookup("77011234567")[0].iso2, "KZ")  # Kazakhstan, not Russia
        self.assertEqual(lookup("79161234567")[0].iso2, "RU")
        self.assertEqual(lookup("390669812345")[0].iso2, "VA")
        self.assertEqual(lookup("390612345678")[0].iso2, "IT")


class CurrencyListTests(TestCase):
    def setUp(self):
        call_command("seed_lookups", verbosity=0)

    def test_every_currency_in_use_is_offered(self):
        from core.models import Currency
        self.assertGreaterEqual(Currency.objects.count(), 150)
        for code in ("AOA", "NGN", "ZAR", "INR", "CAD", "AED", "XOF", "XAF"):
            self.assertTrue(Currency.objects.filter(code=code).exists(), code)
        self.assertEqual(Currency.objects.get(code="GBP").symbol, "£")
        self.assertTrue(all(len(c.symbol) <= 4 for c in Currency.objects.all()))

    def test_new_accounts_and_ranges_start_on_the_portal_currency(self):
        from core import tenancy
        from crm.views import AccountForm
        from inventory.views import BillingGroupForm
        from tests.base import make_portal
        portal = make_portal(default_currency="USD")
        with tenancy.use_tenant(portal):
            self.assertEqual(AccountForm().initial["currency"].code, "USD")
            self.assertEqual(BillingGroupForm().initial["currency"].code, "USD")
