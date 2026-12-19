"""Issue #119 (decided by Jaden, 18 Dec 2026): on one Supplier trunk,
- a call to OUR number terminates on our platform and is billed through the number's billing group (unchanged);
- a call to a number NOT ours is sent back and unbilled (it may be listed, never charged);
- a call to a number NOT ours that we carry on to a Client is wholesale traffic: billable, on the Supplier's
  normal invoice as its own line, and in the monthly totals kept after records are cleared.
Each call's Money in must appear exactly once.
"""
from datetime import timedelta
from decimal import Decimal

from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from core.models import Country, Currency
from crm import statements as st
from crm.models import Account, Document
from inventory.models import BillingGroup
from tests.base import PortalMixin
from voice.models import Call


class CarriedOnCallsAreBilled(PortalMixin, TestCase):
    def setUp(self):
        call_command("seed_lookups", verbosity=0)
        self.uk = Country.objects.get(name="United Kingdom")
        gbp = Currency.objects.get(code="GBP")
        self.sup = Account.objects.create(title="Full stream Supplier", is_supplier=True, voice_onward=True,
                                          record_sent_back=True, currency=gbp)
        self.ours = Account.objects.create(title="Numbers Client", is_client=True, client_kind="numbers")
        self.route = Account.objects.create(title="Route", is_client=True, client_kind="route")
        self.g = BillingGroup.objects.create(supplier=self.sup, title="Our UK block", routing_type="voice",
                                             country=self.uk, currency=gbp)
        from inventory import services
        from inventory.models import Number
        services.add_numbers(self.g, ["442079460000"])
        self.first, self.last = st.month_bounds(None)  # last month
        self.when = timezone.make_aware(timezone.datetime.combine(self.first + timedelta(days=3),
                                                                  timezone.datetime.min.time()))
        common = dict(start_stamp=self.when, supplier=self.sup, billsec=60, billable_seconds=60)
        # Ours: billed through the billing group (Money in 0.06).
        Call.objects.create(uuid="ours", number_called="442079460000", client=self.ours, billing_group=self.g,
                            number=Number.objects.get(number="442079460000"),
                            currency="GBP", due_in=Decimal("0.06"), due_out=Decimal("0.04"), country=self.uk,
                            **common)
        # Not ours, carried on to a Client (Money in 0.01).
        Call.objects.create(uuid="carried", number_called="447700900999", client=self.route, service="Carried on",
                            currency="GBP", due_in=Decimal("0.01"), due_out=Decimal("0.005"), country=self.uk,
                            **common)
        # Not ours, sent back: listed for the Supplier, no money.
        Call.objects.create(uuid="sent-back", number_called="447700900888", **{**common, "billsec": 0,
                                                                              "billable_seconds": 0})

    def range(self):
        return st.aware_range(self.first, self.last)

    def test_supplier_invoice_has_both_calls_once(self):
        t = st.totals(st.volumes(self.sup, st.SUPPLIER, *self.range()))
        self.assertEqual(t["calls"], 2, "carried-on call missing (or sent-back call counted)")
        self.assertEqual(t["voice_amount"], Decimal("0.07"))
        doc = st.create_document(self.sup, Document.INVOICE, self.first, self.last)
        self.assertEqual((doc.calls, doc.voice_amount, doc.total), (2, Decimal("0.07"), Decimal("0.07")))

    def test_carried_on_calls_are_their_own_line(self):
        by_group = {r["key"]: (r["calls"], r["voice_amount"])
                    for r in st.volumes(self.sup, st.SUPPLIER, *self.range(), by="group") if r["calls"]}
        self.assertEqual(by_group, {"Our UK block": (1, Decimal("0.06")),
                                    st.CARRIED_ON_CALLS: (1, Decimal("0.01"))})
        by_country = {r["key"] for r in st.volumes(self.sup, st.SUPPLIER, *self.range(), by="country")}
        self.assertEqual(by_country, {"United Kingdom"})

    def test_sent_back_call_never_billed(self):
        rows = st.volumes(self.sup, st.SUPPLIER, *self.range(), by="number")
        self.assertNotIn("447700900888", {r["key"] for r in rows})

    def test_client_side_unchanged(self):
        t = st.totals(st.volumes(self.route, st.CLIENT, *self.range()))
        self.assertEqual((t["calls"], t["voice_amount"]), (1, Decimal("0.005")))
        by_group = {r["key"] for r in st.volumes(self.route, st.CLIENT, *self.range(), by="group")}
        self.assertEqual(by_group, {st.CARRIED_ON_CALLS})
        t = st.totals(st.volumes(self.ours, st.CLIENT, *self.range()))
        self.assertEqual((t["calls"], t["voice_amount"]), (1, Decimal("0.04")))

    def test_monthly_totals_kept_after_clearing_include_carried_on(self):
        from core.retention import _month_totals
        from crm.models import RecordTotal as T
        start, _ = self.range()
        start = start.replace(day=1)
        end = (start + timedelta(days=32)).replace(day=1)
        rows = [r for r in _month_totals(self.tenant, start, end) if r[0] == T.VOICE and r[1] == "supplier"]
        self.assertEqual([(r[2], r[4], r[7]) for r in rows], [(self.sup.pk, 2, Decimal("0.07"))])

    def test_bill_check_compares_the_same_calls_as_the_invoice(self):
        from reconcile import engine as rec_engine
        from reconcile.models import Reconciliation as R
        rec = R(account=self.sup, side=R.SUPPLIER, traffic=R.VOICE)
        start, end = self.range()
        got, currencies = rec_engine.ours(rec, timezone.get_current_timezone(), start, end + timedelta(seconds=1))
        self.assertEqual(sum(g["count"] for g in got), 2)
        self.assertEqual(sum(g["amount"] for g in got), Decimal("0.07"))
        self.assertEqual({g["country"] for g in got}, {self.uk.pk})
        self.assertEqual(currencies, ["GBP"])
