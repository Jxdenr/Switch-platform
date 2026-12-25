"""#396: pasted or CSV numbers with a typo or a spreadsheet quirk must never add a different number."""
from django.test import SimpleTestCase, TestCase

from inventory.models import Number
from tests import test_flows as flows
from tests.base import PortalMixin

from inventory.services import parse_number_list, range_numbers, rejected_lines


class PasteJunk(SimpleTestCase):
    def test_quirks_are_read_as_the_right_number(self):
        self.assertEqual(parse_number_list("447700900100.0"), ["447700900100"])
        self.assertEqual(parse_number_list("+44 (0) 7700 900100"), ["447700900100"])
        self.assertEqual(parse_number_list("+44 7700 900100"), ["447700900100"])
        self.assertEqual(parse_number_list("UK, 447700900100"), ["447700900100"])

    def test_typos_are_skipped_not_changed(self):
        for bad in ("4477OO900100", "٤٤٧٧٠٠٩٠٠١٠٠", "tel:447700900100", "４４７７００９００１００"):
            self.assertEqual(parse_number_list(bad), [], bad)
            self.assertEqual(len(rejected_lines(bad)), 1, bad)

    def test_good_and_bad_lines_together(self):
        text = "447700900100\n4477OO900101\n447700900102.0"
        self.assertEqual(parse_number_list(text), ["447700900100", "447700900102"])
        self.assertEqual(rejected_lines(text), ["4477OO900101"])

    def test_range_start(self):
        self.assertEqual(range_numbers("447700900100.0", 2), ["447700900100", "447700900101"])
        with self.assertRaises(ValueError):
            range_numbers("4477OO900100", 2)


class RangeForm(PortalMixin, TestCase):
    """Same rule on the Numbers page's range mode (it reads the start itself)."""
    setUp = flows.FlowTests.setUp

    def test_range_with_a_letter_adds_nothing(self):
        r = self.client.post("/numbers/add/", {"billing_group": self.group.pk, "mode": "range",
                                                "start": "4477OO900100", "quantity": 3})
        self.assertEqual(Number.objects.count(), 0)
        self.assertContains(r, "letters or other characters")
