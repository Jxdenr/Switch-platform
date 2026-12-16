"""demo_data --volume: lots of realistic test traffic for a test copy (core/demo_volume.py)."""
from io import StringIO

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings

from core.models import Tenant
from core.tenancy import use_tenant


class VolumeTests(TestCase):
    def fill(self, days=3):
        call_command("demo_data", portal="Vol", volume=True, days=days, sms_per_day=60, outbound_per_day=120,
                     calls_per_day=20, stdout=StringIO())

    def test_fills_every_kind_of_record_in_one_portal_and_tops_up(self):
        from crm.models import Account
        from monitor.models import BindEvent
        from sms.models import Message
        from voice.models import Call
        from wholesale.models import CustomerUsage, OutboundMessage as M
        self.fill()
        t = Tenant.objects.get(name="Vol")
        with use_tenant(t):
            self.assertEqual(Account.objects.filter(tags="test-volume").count(), 29)
            msgs = Message.objects.filter(supplier__tags="test-volume")
            self.assertGreater(msgs.count(), 100)
            self.assertTrue(msgs.filter(status=Message.FORWARDED, client_code__in=["http:200", "smpp:0x00"]).exists())
            # failures are final, so the real forwarders never retry them against made-up endpoints
            self.assertFalse(msgs.filter(status=Message.FAILED, forward_attempts__lt=5).exists())
            self.assertGreater(Call.objects.filter(uuid__startswith="tv-").count(), 20)
            out = M.objects.filter(customer__tags="test-volume")
            self.assertTrue(out.filter(status=M.DELIVERED, stat="DELIVRD").exists())
            self.assertTrue(out.filter(buy_rate__gt=0).exists())
            self.assertFalse(out.filter(status=M.QUEUED).exists())  # nothing for the router to send
            self.assertTrue(CustomerUsage.objects.exists())
            self.assertTrue(BindEvent.objects.filter(account__tags="test-volume").exists())
            n, last = msgs.count(), msgs.order_by("-received_at")[0].received_at
        self.fill()  # a top-up only adds what came after the last message: nothing is doubled
        with use_tenant(t):
            self.assertEqual(Message.objects.filter(supplier__tags="test-volume", received_at__lte=last).count(), n)

    @override_settings(APP_ENV="production")
    def test_refused_on_the_live_copy(self):
        with self.assertRaisesMessage(CommandError, "live copy"):
            call_command("demo_data", volume=True, stdout=StringIO())
