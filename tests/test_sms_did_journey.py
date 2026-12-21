"""Synthetic SMS on our numbers, from owner setup through Supplier receipt."""
from decimal import Decimal

from asgiref.sync import async_to_sync
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import TestCase

from core.models import Country, Currency, PaymentTerms
from crm.models import Account, SmppUser
from inventory.models import BillingGroup, Number
from sms import receipts, smpp_server, streams
from sms.models import Message
from tests.base import PortalMixin, make_login


class SmsDidJourney(PortalMixin, TestCase):
    def test_owner_setup_client_acceptance_and_supplier_receipt(self):
        call_command("seed_lookups", verbosity=0)
        self.client.force_login(make_login("sms-owner", self.tenant))
        # Held but unallocated numbers are sent back only when the Supplier opts in.
        supplier = Account.objects.create(title="Synthetic Supplier", is_supplier=True,
                                          send_receipts=True, send_back_undeliverable=True)
        client = Account.objects.create(title="Synthetic Client", is_client=True)
        terms = PaymentTerms.objects.get(title="30/45")
        did, spare = "442079460100", "442079460101"
        response = self.client.post("/billing-groups/new/", {
            "supplier": supplier.pk, "title": "Synthetic SMS", "routing_type": "sms", "active": "on",
            "country": Country.objects.get(name="United Kingdom").pk,
            "currency": Currency.objects.get(code="GBP").pk,
            "billing_increment_first": 1, "billing_increment_next": 1, "min_duration": 0,
            "rates-TOTAL_FORMS": 1, "rates-INITIAL_FORMS": 0,
            "rates-0-channel": "sms", "rates-0-slot": 1, "rates-0-payment_terms": terms.pk,
            "rates-0-rate_in": "0.06", "rates-0-rate_out": "0.04",
        })
        self.assertEqual(response.status_code, 302)
        group = BillingGroup.objects.get(supplier=supplier, title="Synthetic SMS")
        csv = f"Number,Label\r\n+{did},Assigned\r\n+{spare},Spare\r\n"
        response = self.client.post("/numbers/add/", {
            "billing_group": group.pk, "mode": "csv",
            "file": SimpleUploadedFile("sms.csv", csv.encode(), content_type="text/csv"),
        })
        self.assertRedirects(response, f"/numbers/?group={group.pk}", fetch_redirect_response=False)
        numbers = Number.objects.filter(billing_group=group)
        self.assertCountEqual(numbers.values_list("number", flat=True), [did, spare])
        selection = {"action": "allocate", "ids": [numbers.get(number=did).pk]}
        self.assertEqual(self.client.post("/numbers/bulk/", selection).status_code, 200)
        response = self.client.post("/numbers/bulk/", {
            **selection, "confirm": "1", "client": client.pk, "payment_terms": terms.pk, "use_for": "sms",
        })
        self.assertEqual(response.status_code, 302)

        def login(account, role):
            response = self.client.post(f"/accounts/{account.pk}/smpp-user/new/", {
                "title": account.title, "role": role, "username": "did" + role,
                "password": "test123", "enabled": "on",
            })
            self.assertEqual(response.status_code, 302)
            return SmppUser.objects.get(account=account, role=role)

        inbound = login(supplier, SmppUser.SUPPLIER)
        outbound = login(client, SmppUser.CLIENT)
        sender, body = "Example", "Synthetic message"

        def submit(number):
            header = bytearray(smpp_server.message_head(sender, number, 0, 0))
            header[-4] = 1  # registered_delivery
            return streams.smpp_submit(inbound.pk, bytes(header) + bytes([len(body)]) + body.encode())

        status, message_id = submit(did)
        self.assertEqual(status, 0)
        msg = Message.objects.get(uuid=message_id, supplier=supplier, client=client)
        self.assertEqual(async_to_sync(smpp_server.due_for)(outbound.pk, []),
                         [(msg.pk, sender, did, body)])
        self.assertEqual(receipts.claim(inbound.pk), [])
        async_to_sync(smpp_server.delivery_result)(msg.pk, True, code="smpp:0x00")
        msg.refresh_from_db()
        self.assertEqual(msg.status, Message.FORWARDED)
        self.assertEqual((msg.currency, msg.rate_in, msg.rate_out), ("GBP", Decimal("0.06"), Decimal("0.04")))
        [(pk, receipt)] = receipts.claim(inbound.pk)
        self.assertEqual(pk, msg.pk)
        self.assertIn(f"id:{message_id}".encode(), receipt)
        self.assertIn(b"stat:DELIVRD", receipt)
        receipts.result(pk, True)
        msg.refresh_from_db()
        self.assertEqual(msg.receipt_state, "sent")
        self.assertEqual(submit(spare), (0x0B, ""))
        self.assertEqual(async_to_sync(smpp_server.due_for)(outbound.pk, []), [])
        self.assertEqual(receipts.claim(inbound.pk), [])
