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
