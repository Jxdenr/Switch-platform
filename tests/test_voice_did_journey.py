"""An owner's DID workflow through the portal and synthetic FreeSWITCH endpoints."""
import json
from decimal import Decimal

from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone

from core.models import Country, Currency, PaymentTerms
from crm.models import Account
from inventory.models import Allocation, BillingGroup, BillingGroupRate, Number
from tests.base import PortalMixin, make_login
from tests.test_voice_switch import actions, fs_post
from voice.models import Call


@override_settings(INGEST_TOKEN="synthetic")
class VoiceDidJourney(PortalMixin, TestCase):
    def test_upload_allocate_route_and_record(self):
        call_command("seed_lookups", verbosity=0)
        self.client.force_login(make_login("did-owner", self.tenant))
        supplier = Account.objects.create(title="Synthetic Supplier", is_supplier=True)
        client = Account.objects.create(title="Synthetic Client", is_client=True)
        terms = PaymentTerms.objects.get(title="30/45")
        country = Country.objects.get(name="United Kingdom")
        currency = Currency.objects.get(code="GBP")
        did, spare, sms = "442079460100", "442079460101", "442079460102"

        def upload(channel, numbers):
            group = BillingGroup.objects.create(
                supplier=supplier, title="Synthetic " + channel, routing_type=channel,
                country=country, currency=currency, billing_increment_first=1, billing_increment_next=1)
            BillingGroupRate.objects.create(billing_group=group, channel=channel, slot=1,
                                            payment_terms=terms, rate_in=Decimal("0.06"), rate_out=Decimal("0.04"))
            csv = "Number,Label\r\n" + "".join(f"+{n},Synthetic\r\n" for n in numbers)
            response = self.client.post("/numbers/add/", {
                "billing_group": group.pk, "mode": "csv",
                "file": SimpleUploadedFile("dids.csv", csv.encode(), content_type="text/csv"),
            })
            self.assertRedirects(response, f"/numbers/?group={group.pk}", fetch_redirect_response=False)
            self.assertCountEqual(Number.objects.filter(billing_group=group).values_list("number", flat=True), numbers)
            return group

        group = upload("voice", [did, spare])
        upload("sms", [sms])
        for digits, channel in ((did, "voice"), (sms, "sms")):
            number = Number.objects.get(number=digits)
            selection = {"action": "allocate", "ids": [number.pk]}
            self.assertEqual(self.client.post("/numbers/bulk/", selection).status_code, 200)
            response = self.client.post("/numbers/bulk/", {
                **selection, "confirm": "1", "client": client.pk,
                "payment_terms": terms.pk, "use_for": channel,
            })
            self.assertEqual(response.status_code, 302)
            allocation = Allocation.objects.get(number=number, ends_at__isnull=True)
            self.assertEqual((allocation.channel, allocation.client), (channel, client))

        origin = "203.0.113.1"
        response = self.client.post(f"/accounts/{supplier.pk}/origination-ip/new/", {
            "title": "Synthetic origin", "ip": origin, "ip_type": "B", "number_format": "international",
        })
        self.assertEqual(response.status_code, 302)
        response = self.client.post(f"/accounts/{client.pk}/termination-ip/new/", {
            "title": "Synthetic destination", "ip": "198.51.100.1", "priority": 1,
            "tech_prefix": "1234#", "number_format": "national",
        })
        self.assertEqual(response.status_code, 302)

        def dial(digits, key):
            response = self.client.post("/api/voice/dialplan/?token=synthetic", fs_post(digits, uuid=key, ip=origin))
            self.assertEqual(response.status_code, 200)
            return actions(response.content)

        steps = dial(did, "did-connected")
        self.assertIn(("set", "switch_route_number=" + did), steps)
        self.assertEqual([v for k, v in steps if k == "bridge"], ["sofia/external/1234#02079460100@198.51.100.1"])

        end = int(timezone.now().timestamp())
        cdr = {"variables": {
            "uuid": "did-connected", "destination_number": did, "caller_id_number": "447700900123",
            "sip_network_ip": origin, "start_epoch": str(end - 32), "answer_epoch": str(end - 30),
            "end_epoch": str(end), "billsec": "30", "duration": "32",
            "hangup_cause": "NORMAL_CLEARING", "hangup_cause_q850": "16", "sip_term_status": "200",
        }}
        response = self.client.post("/ingest/freeswitch/?token=synthetic", data=json.dumps(cdr),
                                    content_type="application/json")
        self.assertEqual(response.status_code, 200)
        call = Call.objects.get(uuid="did-connected")
        self.assertEqual((call.supplier, call.client, call.billing_group), (supplier, client, group))
        self.assertEqual((call.number_called, call.sip_code, call.billable_seconds), (did, 200, 30))
        self.assertEqual((call.currency, call.due_in, call.due_out), ("GBP", Decimal("0.03"), Decimal("0.02")))

        for digits, code, cause in ((spare, 404, 1), (sms, 403, 21)):
            with self.subTest(code=code):
                steps = dial(digits, f"did-refused-{code}")
                self.assertNotIn("bridge", dict(steps))
                self.assertIn(("set", f"sip_rh_Reason=Q.850;cause={cause}"), steps)
                self.assertTrue(any(k == "respond" and v.startswith(f"{code} ") for k, v in steps))
