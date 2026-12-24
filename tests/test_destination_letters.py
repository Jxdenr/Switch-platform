"""#375: a destination with letters or other junk must be refused, not silently turned into another number."""
from unittest import expectedFailure

from django.test import TestCase

from tests.base import PortalMixin
from tests.test_wholesale import fields, world
from wholesale import engine
from wholesale.models import ApiKey, OutboundMessage as M


class DestinationJunk(PortalMixin, TestCase):
    def setUp(self):
        world(self, balance="100")
        self.key = ApiKey.objects.create(account=self.cust_acc, title="Synthetic", tps=100)

    def test_usual_formatting_is_still_fine(self):
        for dest in ("+44 7700 900123", "0044-7700-900123", "(44) 7700.900123"):
            r = engine.accept(self.cust_acc, fields(dest=dest))
            self.assertEqual(r.status, engine.ROK, dest)
            self.assertEqual(r.message.destination, "447700900123")

    @expectedFailure  # #375
    def test_letters_in_the_number_are_refused_over_smpp(self):
        # A typed letter O instead of a zero used to be dropped, sending (and charging) a different number.
        for dest in ("44770090O123", "4477009001x23", "44770090012³", "tel:447700900123"):
            r = engine.accept(self.cust_acc, fields(dest=dest))
            self.assertEqual(r.status, engine.RINVDSTADR, dest)
            self.assertEqual(r.message.status, M.REFUSED)

    @expectedFailure  # #375
    def test_letters_in_the_number_are_refused_over_http(self):
        r = self.client.post("/api/wholesale/send/", {"to": "44770090O123", "from": "Example", "text": "hi"},
                             HTTP_X_API_KEY=self.key.key)
        self.assertEqual(r.status_code, 400)
        self.assertFalse(M.objects.filter(status=M.QUEUED).exists())
