"""Number searches on every records page: Starts with / Contains, and a search that can't match shows no rows
(Jaden, 2026-12-25: "When I search a number it just refreshes and nothing changes")."""
from datetime import timedelta

from django.core.management import call_command
from django.test import SimpleTestCase, TestCase
from django.utils import timezone

from core import numsearch
from crm.models import Account
from sms.models import Message
from voice.models import Call
from tests.base import PortalMixin, make_login


class Rules(SimpleTestCase):
    def test_digits(self):
        self.assertEqual(numsearch.digits("+44 7700-900 (1)"), "4477009001")
        self.assertEqual(numsearch.digits("0044 77"), "4477")
        for junk in ("+", "abc", "  ", "44a", "-"):
            self.assertEqual(numsearch.digits(junk), "", junk)

    def test_no_digits_matches_nothing(self):
        self.assertIsNone(numsearch.number_q("destination", "+"))
        self.assertIsNone(numsearch.number_q("destination", "abc"))
        self.assertIsNotNone(numsearch.number_q("source", "BANK", words_ok=True))


class Pages(PortalMixin, TestCase):
    def setUp(self):
        call_command("seed_lookups", verbosity=0)
        now = timezone.now()
        self.owner = make_login("owner", self.tenant)
        self.client.force_login(self.owner)
        for i, (to, frm) in enumerate([("220872441108", "393510926885"), ("5977244916", "+15185599647"),
                                       ("447700900123", "14844195146")]):
            Call.objects.create(tenant=self.tenant, uuid=f"c{i}", start_stamp=now - timedelta(minutes=5 + i),
                                number_called=to, caller_id=frm)
        sup = Account.objects.create(title="Example Supplier", is_supplier=True)
        for i, (to, frm) in enumerate([("447700900123", "BANKCO"), ("220872441108", "4477001")]):
            Message.objects.create(supplier=sup, destination=to, source=frm, body="hello",
                                   received_at=now - timedelta(minutes=5 + i))

    def calls(self, q):
        return self.client.get("/voice/cdrs/?" + q).context["page"].paginator.count

    def sms(self, q):
        return self.client.get("/sms/records/?" + q).context["page"].paginator.count

    def test_call_records(self):
        self.assertEqual(self.calls(""), 3)
        self.assertEqual(self.calls("caller=51"), 0)                         # Starts with by default
        self.assertEqual(self.calls("caller=51&caller_match=contains"), 3)   # 51 is inside all three
        self.assertEqual(self.calls("caller=1518"), 1)                       # stored as +1518…
        self.assertEqual(self.calls("caller=%2B1518"), 1)
        self.assertEqual(self.calls("number=00220"), 1)
        self.assertEqual(self.calls("number=%2B44+7700"), 1)
        for junk in ("caller=%2B", "number=abc", "number=999999"):
            r = self.client.get("/voice/cdrs/?" + junk)
            self.assertEqual(r.context["page"].paginator.count, 0, junk)
            self.assertEqual(r.context["totals"]["calls"], 0, junk)
            self.assertEqual(len(r.context["hb"]["active"]), 1, junk)  # the chip still shows what was typed

    def test_sms_records(self):
        self.assertEqual(self.sms("destination=44"), 1)
        self.assertEqual(self.sms("destination=44&destination_match=contains"), 2)
        self.assertEqual(self.sms("destination=%2B"), 0)
        self.assertEqual(self.sms("source=bank"), 1)                         # sender IDs can be words
        self.assertEqual(self.sms("source=co&source_match=contains"), 1)
        self.assertEqual(self.sms("source=4477"), 1)

    def test_panel_offers_both_choices(self):
        html = self.client.get("/voice/cdrs/?caller=51&caller_match=contains").content.decode()
        self.assertIn('name="caller_match"', html)
        self.assertIn('<option value="contains" title="Numbers with what you type anywhere in them." selected>', html)
        self.assertIn("Caller ID contains:", html)
        self.assertNotIn('type="hidden" name="caller_match"', html)

    def test_numbers_page(self):
        from inventory.models import Number  # noqa: F401  (page loads with no numbers)
        r = self.client.get("/numbers/?q=abc")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.context["page"].paginator.count, 0)


class UnicodeDigits(SimpleTestCase):
    """#398: a search typed in Arabic or full-width digits finds the number we store in ASCII."""

    def test_arabic_and_full_width_digits(self):
        self.assertEqual(numsearch.digits("٤٤٧٧٠٠"), "447700")
        self.assertEqual(numsearch.digits("٠٠٤٤٧٧"), "4477")
        self.assertEqual(numsearch.digits("٤٤a"), "")
