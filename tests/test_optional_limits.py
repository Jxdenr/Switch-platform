"""Optional limits and the voice/account settings that used to be stored but did nothing.

Every control here is off until someone fills it in, so each test also checks the default lets
traffic through."""
from datetime import timedelta
from decimal import Decimal
from unittest import mock

from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone

from tests.base import PortalMixin, make_login, make_portal, public_dns
from tests.test_wholesale import fields, world
from core import tenancy
from core.iplock import ip_allowed, validate_ip_list
from core.models import Country, Currency, PaymentTerms
from crm.models import (Account, Notification, NotificationEvent, OriginationIp, Prefix, SmppUser, TerminationIp)
from crm.notify import notify, push_notifications
from inventory import services
from inventory.models import BillingGroup, BillingGroupRate, Number
from voice.models import ActiveCall
from voice.routing import authorise, hangup
from wholesale import engine
from wholesale.models import ApiKey, Customer, OutboundMessage as M


class IpLockTests(TestCase):
    def test_blank_means_any_and_ranges_work(self):
        self.assertTrue(ip_allowed("", "203.0.113.5"))
        self.assertTrue(ip_allowed("203.0.113.5", "203.0.113.5"))
        self.assertTrue(ip_allowed("198.51.100.1, 203.0.113.0/24", "203.0.113.77"))
        self.assertFalse(ip_allowed("203.0.113.0/24", "198.51.100.1"))
        self.assertFalse(ip_allowed("203.0.113.0/24", None))
        validate_ip_list("203.0.113.5, 2001:db8::/32")
        with self.assertRaises(Exception):
            validate_ip_list("203.0.113.5, not-an-ip")

    def test_binds_and_keys_accept_ranges(self):
        t = make_portal()
        with tenancy.use_tenant(t):
            acc = Account.objects.create(title="A")
            key = ApiKey.objects.create(account=acc, title="k", ip="203.0.113.0/28")
            self.assertTrue(key.allows("203.0.113.9"))
            self.assertFalse(key.allows("203.0.113.99"))
            u = SmppUser.objects.create(account=acc, title="s", username="ranged", password="pw", ip="10.0.0.0/8")
        from asgiref.sync import async_to_sync
        from sms.smpp_server import authenticate
        with tenancy.all_tenants():
            self.assertIsNotNone(async_to_sync(authenticate)("ranged", "pw", "10.1.2.3")[0])
            self.assertIsNone(async_to_sync(authenticate)("ranged", "pw", "11.1.2.3")[0])
        self.assertTrue(u.pk)


class LoginIpLockTests(TestCase):
    def setUp(self):
        self.t = make_portal()
        self.owner = make_login("owner", self.t)
        self.member = make_login("member", self.t, role="member")

    def test_no_lock_by_default(self):
        r = self.client.post("/login/", {"username": "member", "password": "pass-12345678"}, REMOTE_ADDR="198.51.100.9")
        self.assertEqual(r.status_code, 302)

    def test_locked_login_only_works_from_its_ips(self):
        self.member.profile.__class__.objects.filter(pk=self.member.profile.pk).update(allowed_ips="203.0.113.0/24")
        r = self.client.post("/login/", {"username": "member", "password": "pass-12345678"}, REMOTE_ADDR="198.51.100.9")
        self.assertContains(r, "approved IP addresses")
        r = self.client.post("/login/", {"username": "member", "password": "pass-12345678"}, REMOTE_ADDR="203.0.113.4")
        self.assertEqual(r.status_code, 302)
        # Same session, now from somewhere else: signed out.
        r = self.client.get("/", REMOTE_ADDR="198.51.100.9")
        self.assertTrue(r["Location"].startswith("/login/"))

    def test_owner_sets_lock_but_cant_lock_themself_out(self):
        self.client.force_login(self.owner)
        p = self.member.profile
        r = self.client.post(f"/team/{p.pk}/", {"first_name": "M", "email": "member@example.com", "role": "member",
                                               "sections": ["sms"], "allowed_ips": "203.0.113.5  203.0.113.6"})
        self.assertEqual(r.status_code, 302)
        p.refresh_from_db()
        self.assertEqual(p.allowed_ips, "203.0.113.5, 203.0.113.6")
        po = self.owner.profile
        r = self.client.post(f"/team/{po.pk}/", {"first_name": "O", "email": "owner@example.com", "role": "owner",
                                                "allowed_ips": "203.0.113.5"}, REMOTE_ADDR="198.51.100.1")
        self.assertContains(r, "lock yourself out")
        po.refresh_from_db()
        self.assertEqual(po.allowed_ips, "")
        r = self.client.post(f"/team/{p.pk}/", {"first_name": "M", "email": "member@example.com", "role": "member",
                                               "sections": ["sms"], "allowed_ips": "nope"})
        self.assertContains(r, "Not an IP address")


class WholesaleLimitTests(PortalMixin, TestCase):
    def setUp(self):
        world(self, balance="0")

    def test_nothing_stops_traffic_by_default(self):
        self.assertEqual(self.cust.credit_mode, Customer.CREDIT_OFF)
        for _ in range(3):
            self.assertEqual(engine.accept(self.cust_acc, fields()).status, engine.ROK)
        self.cust.refresh_from_db()
        self.assertEqual(self.cust.balance, Decimal("-0.09"))  # tracked, not enforced
        self.assertFalse(self.cust.out_of_credit)

    def test_monthly_message_cap(self):
        Customer.objects.filter(pk=self.cust.pk).update(monthly_limit=2)
        engine.accept(self.cust_acc, fields())
        engine.accept(self.cust_acc, fields())
        r = engine.accept(self.cust_acc, fields())
        self.assertEqual((r.status, r.reason), (engine.RTHROTTLED, "Monthly cap of 2 messages reached"))

    def test_daily_and_monthly_spend_caps(self):
        Customer.objects.filter(pk=self.cust.pk).update(daily_spend_cap=Decimal("0.06"))
        self.assertEqual(engine.accept(self.cust_acc, fields()).status, engine.ROK)
        self.assertEqual(engine.accept(self.cust_acc, fields()).status, engine.ROK)
        r = engine.accept(self.cust_acc, fields())
        self.assertEqual(r.status, engine.RTHROTTLED)
        self.assertIn("Daily spend cap", r.reason)
        # Yesterday's spend doesn't count today, but it does count for the month.
        M.objects.update(created_at=timezone.now() - timedelta(days=1))
        Customer.objects.filter(pk=self.cust.pk).update(daily_spend_cap=None, monthly_spend_cap=Decimal("0.06"))
        r = engine.accept(self.cust_acc, fields())
        if timezone.localtime().day == 1:  # yesterday was last month
            self.assertEqual(r.status, engine.ROK)
        else:
            self.assertIn("Monthly spend cap", r.reason)

    def test_blocked_destinations(self):
        self.cust.blocked_countries.add(self.uk)
        r = engine.accept(self.cust_acc, fields())
        self.assertEqual(r.status, engine.RINVDSTADR)
        self.assertIn("blocked destination", r.reason)

    def test_limit_tells_notification_url_once_a_day(self):
        Notification.objects.create(account=self.cust_acc, url="https://example.com/hook")
        Customer.objects.filter(pk=self.cust.pk).update(credit_mode=Customer.CREDIT_PREPAID)
        engine.accept(self.cust_acc, fields())
        engine.accept(self.cust_acc, fields())
        ev = NotificationEvent.objects.get()
        self.assertEqual((ev.event, ev.data["limit"], ev.data["account"]), ("limit.reached", "credit", "Buyer Ltd"))

    def test_low_balance_notification(self):
        Notification.objects.create(account=self.cust_acc, url="https://example.com/hook")
        Customer.objects.filter(pk=self.cust.pk).update(balance=Decimal("1.01"), low_balance_alert=Decimal("1"))
        with self.captureOnCommitCallbacks(execute=True):
            engine.accept(self.cust_acc, fields())
        self.assertEqual(NotificationEvent.objects.get().event, "balance.low")

    def test_customer_form_saves_new_settings(self):
        owner = make_login("o", self.tenant)
        self.client.force_login(owner)
        self.assertContains(self.client.get(f"/wholesale/accounts/{self.cust_acc.pk}/"), "Stop traffic for money")
        r = self.client.post(f"/wholesale/accounts/{self.cust_acc.pk}/", {
            "action": "customer", "enabled": "on", "charge_on": "accepted", "credit_mode": "limit",
            "credit_limit": "", "blocked_countries": [self.uk.pk]}, follow=True)
        self.assertContains(r, "Enter how much they may owe")
        self.cust.refresh_from_db()
        self.assertEqual(self.cust.credit_mode, "off")
        r = self.client.post(f"/wholesale/accounts/{self.cust_acc.pk}/", {
            "action": "customer", "enabled": "on", "charge_on": "accepted", "credit_mode": "limit",
            "credit_limit": "50", "monthly_spend_cap": "100", "blocked_countries": [self.uk.pk]})
        self.assertIn(r.status_code, (200, 302))
        self.cust.refresh_from_db()
        self.assertEqual((self.cust.credit_mode, self.cust.monthly_spend_cap), ("limit", Decimal("100")))
        self.assertEqual(list(self.cust.blocked_countries.all()), [self.uk])


@override_settings(APP_ENV="production")  # live behaviour: really POSTs
class NotificationTests(PortalMixin, TestCase):
    def setUp(self):
        public_dns(self)

    def test_no_url_no_event_and_delivery_retries(self):
        acc = Account.objects.create(title="Acme")
        self.assertEqual(notify(acc, "bind.down"), 0)
        Notification.objects.create(account=acc, url="https://example.com/hook")
        self.assertEqual(notify(acc, "bind.down", bind="b"), 1)
        with tenancy.all_tenants(), mock.patch("requests.post") as post:
            post.return_value.status_code = 500
            push_notifications()
            ev = NotificationEvent.objects.get()
            self.assertEqual((ev.attempts, ev.sent_at, ev.last_error), (1, None, "HTTP 500"))
            push_notifications()  # backing off: not retried straight away
            self.assertEqual(post.call_count, 1)
            NotificationEvent.objects.update(last_attempt_at=timezone.now() - timedelta(minutes=5))
            post.return_value.status_code = 200
            push_notifications()
            ev.refresh_from_db()
            self.assertIsNotNone(ev.sent_at)
            self.assertEqual(post.call_args.kwargs["json"]["event"], "bind.down")

    def test_smpp_bind_up_and_down_notify(self):
        from asgiref.sync import async_to_sync
        from sms.smpp_server import set_bound
        acc = Account.objects.create(title="Acme")
        Notification.objects.create(account=acc, url="https://example.com/hook")
        u = SmppUser.objects.create(account=acc, title="main", username="acme1", password="pw")
        with tenancy.all_tenants():
            async_to_sync(set_bound)(u.pk, True)
            async_to_sync(set_bound)(u.pk, True)  # no change, no event
            async_to_sync(set_bound)(u.pk, False)
        self.assertEqual(list(NotificationEvent.objects.order_by("pk").values_list("event", flat=True)),
                         ["bind.up", "bind.down"])


class SupplierPrefixTests(PortalMixin, TestCase):
    def test_add_numbers_checks_prefix_only_when_set(self):
        call_command("seed_lookups", verbosity=0)
        sup = Account.objects.create(title="Sup", is_supplier=True)
        g = BillingGroup.objects.create(supplier=sup, title="G", country=Country.objects.get(name="United Kingdom"),
                                        currency=Currency.objects.get(code="GBP"))
        self.client.force_login(make_login("o", self.tenant))
        post = {"billing_group": g.pk, "mode": "list", "numbers": "447700900001\n447800900001"}
        self.client.post("/numbers/add/", post)
        self.assertEqual(Number.objects.count(), 2)  # no prefixes: anything goes
        Prefix.objects.create(account=sup, prefix="447700")
        post["numbers"] = "447700900002\n447800900002"
        r = self.client.post("/numbers/add/", post)
        self.assertContains(r, "don&#x27;t start with Sup&#x27;s number prefixes")
        self.assertEqual(Number.objects.count(), 2)
        post["outside_prefix"] = "on"
        self.client.post("/numbers/add/", post)
        self.assertEqual(Number.objects.count(), 4)


@override_settings(INGEST_TOKEN="t0k")
class CallSetupTests(PortalMixin, TestCase):
    def setUp(self):
        call_command("seed_lookups", verbosity=0)
        terms = PaymentTerms.objects.get(title="30/45")
        self.sup = Account.objects.create(title="Sup", is_supplier=True)
        self.cli = Account.objects.create(title="Cli", is_client=True)
        self.g = BillingGroup.objects.create(supplier=self.sup, title="Voice", routing_type="voice",
                                             country=Country.objects.get(name="United Kingdom"),
                                             currency=Currency.objects.get(code="GBP"))
        BillingGroupRate.objects.create(billing_group=self.g, channel="voice", slot=1, payment_terms=terms,
                                        rate_in=Decimal("0.06"), rate_out=Decimal("0.04"))
        services.add_numbers(self.g, ["442079460000", "442079460001"])
        services.allocate(Number.objects.all(), self.cli, terms)
        TerminationIp.objects.create(account=self.cli, title="backup", ip="198.51.100.2", priority=2)
        TerminationIp.objects.create(account=self.cli, title="main", ip="198.51.100.1", priority=1)

    def call(self, uuid, to="442079460000", **kw):
        with tenancy.all_tenants():
            return authorise(uuid=uuid, to=to, **kw)

    def test_default_takes_call_and_sends_to_termination_ips_in_order(self):
        d = self.call("c1", from_ip="203.0.113.1")
        self.assertTrue(d.allow, d.reason)
        self.assertEqual(d.targets, ["198.51.100.1", "198.51.100.2"])
        self.assertEqual(d.bridge, "sofia/external/442079460000@198.51.100.1|sofia/external/442079460000@198.51.100.2")
        self.assertFalse(ActiveCall.objects.exists())  # nothing to count when no limits are set

    def test_endpoint(self):
        r = self.client.get("/api/voice/route/?token=t0k&uuid=c1&to=%2B442079460000&ip=203.0.113.1")
        self.assertEqual(r.json()["action"], "allow")
        r = self.client.get("/api/voice/route/?token=t0k&uuid=c2&to=449999999999")
        self.assertEqual((r.json()["action"], r.json()["sip_code"]), ("reject", 404))
        self.assertEqual(self.client.get("/api/voice/route/?token=t0k").status_code, 400)

    def test_origination_ips_lock_supplier(self):
        OriginationIp.objects.create(account=self.sup, title="sbc", ip="203.0.113.1")
        self.assertTrue(self.call("c1", from_ip="203.0.113.1").allow)
        d = self.call("c2", from_ip="198.51.100.50")
        self.assertEqual((d.allow, d.sip_code), (False, 403))

    def test_a_number_origination_ip_matches_on_caller(self):
        OriginationIp.objects.create(account=self.sup, title="cli", ip="203.0.113.9", ip_type="A")
        d = self.call("c1", to="15551234567", caller="442079460001", from_ip="203.0.113.9")
        self.assertTrue(d.allow, d.reason)
        self.assertEqual(d.number, "442079460001")

    def test_partial_match_only_when_allowed(self):
        self.assertFalse(self.call("c1", to="44207946000077").allow)
        BillingGroup.objects.filter(pk=self.g.pk).update(allow_partial_match=True)
        d = self.call("c2", to="44207946000077")
        self.assertEqual((d.allow, d.number), (True, "442079460000"))
        from voice.billing import record_call
        c = record_call(uuid="c2", number_called="44207946000077", billsec=60, start=timezone.now())
        self.assertEqual((c.client, c.number.number, c.number_called), (self.cli, "442079460000", "44207946000077"))

    def test_overlapping_and_concurrent_limits(self):
        BillingGroup.objects.filter(pk=self.g.pk).update(restrict_overlapping=True, concurrent_limit=2)
        self.assertTrue(self.call("c1").allow)
        d = self.call("c2")
        self.assertEqual((d.allow, d.sip_code), (False, 486))
        self.assertTrue(self.call("c3", to="442079460001").allow)
        BillingGroup.objects.filter(pk=self.g.pk).update(restrict_overlapping=False)
        d = self.call("c4", to="442079460001")
        self.assertEqual((d.allow, d.sip_code), (False, 503))
        with tenancy.all_tenants():
            hangup("c1")
        self.assertTrue(self.call("c5").allow)
        # A CDR arriving also frees the slot.
        from voice.billing import record_call
        record_call(uuid="c5", number_called="442079460000", billsec=10, start=timezone.now())
        self.assertTrue(self.call("c6").allow)
        # A call we never heard back about stops counting after a few hours.
        ActiveCall.objects.update(started_at=timezone.now() - timedelta(hours=5))
        self.assertTrue(self.call("c7").allow)

    def test_blocked_sms_only_and_unallocated(self):
        Number.objects.filter(number="442079460001").update(blocked=True)
        self.assertEqual(self.call("c1", to="442079460001").sip_code, 403)
        TerminationIp.objects.all().delete()
        self.assertEqual(self.call("c2").sip_code, 480)

    def test_acd_asr_targets_on_voice_stats(self):
        from voice.billing import record_call
        BillingGroup.objects.filter(pk=self.g.pk).update(asr=60, acd=120)
        now = timezone.now()
        for i in range(20):
            record_call(uuid=f"s{i}", number_called="442079460000", billsec=30 if i % 2 else 0, start=now)
        self.client.force_login(make_login("o", self.tenant))
        r = self.client.get("/voice/stats/?by=group")
        self.assertContains(r, "pill warn\" title=\"Under the", count=2)
        BillingGroup.objects.filter(pk=self.g.pk).update(asr=None, acd=None)
        self.assertNotContains(self.client.get("/voice/stats/?by=group"), "pill warn")
