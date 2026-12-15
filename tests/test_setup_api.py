"""Setup API (/api/v1/): keys, rights, portal isolation, all-or-nothing writes, write-only passwords,
single changes through the same ChangeRequest kinds as the portal, and the keys and docs pages."""
import json

from django.core.management import call_command
from django.test import TestCase

from assistant.changes import propose_tool
from assistant.models import ChangeRequest
from assistant.tools import Ctx
from core import tenancy
from core.models import ActivityLog, Profile
from crm.models import Account, SmppUser
from imports.models import ImportBatch
from inventory.models import Allocation, BillingGroup, Number
from setupapi import api
from setupapi.models import SetupKey
from setupapi.spec import openapi
from tests.base import PortalMixin, make_login, make_portal
from tests.explain_audit import missing
from wholesale.models import BuyRate, Customer, RouteEntry, RoutePlan, SellRate

PASSWORD = "Pa55wd!x"

FULL_SETUP = {
    "accounts": [{"name": "Big Carrier", "type": "Supplier", "currency": "GBP"},
                 {"name": "Acme Telecom", "type": "Client", "currency": "GBP", "billing_email": "bill@acme.test"},
                 {"name": "Bulk Sender", "type": "Supplier"}],
    "smpp_logins": [{"account": "Acme Telecom", "username": "acme01", "password": PASSWORD,
                     "role": "Receives SMS from us", "ip": "203.0.113.10"},
                    {"account": "Bulk Sender", "username": "bulk01", "password": PASSWORD,
                     "role": "Outbound SMS supplier"}],
    "connections": [{"account": "Acme Telecom", "host": "198.51.100.7", "port": 2775, "username": "konek",
                     "password": PASSWORD, "use": "Outbound SMS (client)", "tps": 20}],
    "billing_groups": [{"supplier": "Big Carrier", "title": "Big UK mobiles", "country": "GB", "rate_in": "0.02",
                        "rate_out": "0.01", "routing_type": "SMS"}],
    "rates": [{"account": "Bulk Sender", "kind": "Sell", "country": "GB", "rate": "0.03"},
              {"account": "Acme Telecom", "kind": "Buy", "country": "GB", "rate": "0.012"}],
    "route_plans": [{"plan": "Premium", "mode": "Priority order", "country": "GB", "client": "Acme Telecom",
                     "priority": 1}],
}
RANGES = [{"from": "447700900100", "to": "447700900109", "billing_group": "Big UK mobiles",
           "client": "Acme Telecom"}]


class SetupApiBase(PortalMixin, TestCase):
    def setUp(self):
        call_command("seed_lookups", verbosity=0)
        api._buckets.clear()
        self.owner = make_login("owner", self.tenant)
        self.key, self.raw = SetupKey.issue(tenant=self.tenant, user=self.owner, name="Billing system",
                                            can_change=True)

    def call(self, method, path, body=None, raw=None, **extra):
        kw = {"HTTP_AUTHORIZATION": f"Bearer {raw or self.raw}", **extra}
        if body is not None:
            kw.update(data=json.dumps(body), content_type="application/json")
        return getattr(self.client, method.lower())(path, **kw)


class Keys(SetupApiBase):
    def test_no_wrong_or_revoked_key_is_refused(self):
        self.assertEqual(self.client.get("/api/v1/").status_code, 401)
        self.assertEqual(self.call("GET", "/api/v1/", raw="ssk_wrong").status_code, 401)
        self.assertEqual(self.call("GET", "/api/v1/").status_code, 200)
        SetupKey.objects.filter(pk=self.key.pk).update(revoked_at="2026-01-01T00:00:00Z")
        self.assertEqual(self.call("GET", "/api/v1/").status_code, 401)

    def test_key_is_stored_only_as_a_hash(self):
        k = SetupKey.objects.get(pk=self.key.pk)
        self.assertNotIn(self.raw, k.key_hash)
        self.assertTrue(self.raw.startswith(k.shown))
        self.assertEqual(len(k.shown), 12)

    def test_x_api_key_header_also_works(self):
        r = self.client.get("/api/v1/", HTTP_X_API_KEY=self.raw)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["works_as"], "owner")

    def test_read_only_key_cant_write(self):
        _, raw = SetupKey.issue(tenant=self.tenant, user=self.owner, name="Reports", can_change=False)
        self.assertEqual(self.call("GET", "/api/v1/accounts/", raw=raw).status_code, 200)
        r = self.call("POST", "/api/v1/accounts/", {"name": "X", "type": "Client"}, raw=raw)
        self.assertEqual(r.status_code, 403)
        self.assertEqual(r.json()["error"]["code"], "read_only")
        self.assertFalse(Account.objects.filter(title="X").exists())

    def test_ip_locks_on_the_key_and_on_its_login(self):
        SetupKey.objects.filter(pk=self.key.pk).update(allowed_ips="203.0.113.0/24")
        self.assertEqual(self.call("GET", "/api/v1/", REMOTE_ADDR="198.51.100.1").status_code, 403)
        self.assertEqual(self.call("GET", "/api/v1/", REMOTE_ADDR="203.0.113.9").status_code, 200)
        Profile.objects.filter(user=self.owner).update(allowed_ips="10.0.0.1")
        self.assertEqual(self.call("GET", "/api/v1/", REMOTE_ADDR="203.0.113.9").status_code, 403)

    def test_suspended_portal_or_removed_login_is_refused(self):
        self.owner.is_active = False
        self.owner.save()
        self.assertEqual(self.call("GET", "/api/v1/").status_code, 403)

    def test_rate_limit(self):
        codes = [self.call("GET", "/api/v1/").status_code for _ in range(api.BURST + 3)]
        self.assertIn(429, codes)
        self.assertEqual(codes[0], 200)

    def test_portal_isolation(self):
        other = make_portal("Other portal")
        with tenancy.use_tenant(other):
            theirs = Account.objects.create(title="Their Secret Co", is_client=True)
            SmppUser.objects.create(account=theirs, username="theirs01", password="x")
        Account.objects.create(title="Mine", is_client=True)
        r = self.call("GET", "/api/v1/accounts/")
        self.assertEqual([a["name"] for a in r.json()["data"]], ["Mine"])
        self.assertEqual(self.call("GET", f"/api/v1/accounts/{theirs.pk}/").status_code, 404)
        self.assertEqual(self.call("GET", f"/api/v1/connections/smpp_user/{theirs.pk}/").status_code, 404)
        self.assertNotContains(self.call("GET", "/api/v1/connections/"), "theirs01")


class Writes(SetupApiBase):
    def test_full_setup_in_one_call_then_reads(self):
        r = self.call("POST", "/api/v1/setup/", {"rows": FULL_SETUP, "number_ranges": RANGES})
        self.assertEqual(r.status_code, 201, r.content)
        out = r.json()
        self.assertTrue(out["saved"])
        self.assertEqual(out["counts"]["accounts"]["new"], 3)
        self.assertEqual(out["counts"]["numbers"]["new"], 10)
        self.assertEqual(out["counts"]["route_plans"]["new"], 1)
        self.assertNotIn(PASSWORD, r.content.decode())
        self.assertEqual(Allocation.objects.filter(client__title="Acme Telecom").count(), 10)
        acme = Account.objects.get(title="Acme Telecom")
        self.assertTrue(SmppUser.objects.get(username="acme01").enabled)  # API rows start on by default
        self.assertEqual(SmppUser.objects.get(username="bulk01").role, SmppUser.WHOLESALE)
        self.assertTrue(Customer.objects.filter(account__title="Bulk Sender").exists())
        self.assertEqual(SellRate.objects.get(account__title="Bulk Sender").rate, __import__("decimal").Decimal("0.03"))
        self.assertTrue(BuyRate.objects.filter(account=acme).exists())
        plan = RoutePlan.objects.get(title="Premium")
        self.assertEqual(plan.mode, RoutePlan.PRIORITY)
        self.assertEqual(RouteEntry.objects.get(plan=plan).vendor, acme)
        # The record of it keeps no rows (they hold passwords), and it's logged as via API.
        batch = ImportBatch.objects.get()
        self.assertTrue(all(not s["rows"] for s in batch.sheets))
        self.assertTrue(ActivityLog.objects.filter(via="api", action="import.run").exists())
        # Reads: passwords never appear.
        for path in ["/api/v1/accounts/", "/api/v1/connections/", "/api/v1/smpp-logins/", "/api/v1/billing-groups/",
                     "/api/v1/numbers/?client_id=%d" % acme.pk, "/api/v1/rates/?kind=buy", "/api/v1/route-plans/",
                     f"/api/v1/accounts/{acme.pk}/", f"/api/v1/route-plans/{plan.pk}/"]:
            resp = self.call("GET", path)
            self.assertEqual(resp.status_code, 200, path)
            self.assertNotIn(PASSWORD, resp.content.decode(), path)
        self.assertEqual(self.call("GET", f"/api/v1/numbers/?client_id={acme.pk}").json()["total"], 10)
        self.assertEqual(self.call("GET", "/api/v1/numbers/?limit=3&offset=3").json()["data"][0]["number"],
                         "447700900103")
        logins = self.call("GET", "/api/v1/smpp-logins/").json()["data"]
        self.assertEqual({x["username"] for x in logins}, {"acme01", "bulk01"})

    def test_one_bad_row_saves_nothing(self):
        rows = {"accounts": [{"name": "Good Co", "type": "Client"}],
                "smpp_logins": [{"account": "Good Co", "username": "goodco01", "password": "waytoolongpassword"}]}
        r = self.call("POST", "/api/v1/setup/", {"rows": rows})
        self.assertEqual(r.status_code, 422)
        out = r.json()
        self.assertEqual(out["error"]["code"], "invalid_rows")
        self.assertEqual(out["problems"][0]["kind"], "smpp_logins")
        self.assertEqual(out["problems"][0]["row"], 0)
        self.assertFalse(Account.objects.filter(title="Good Co").exists())
        self.assertFalse(ImportBatch.objects.exists())

    def test_check_only_saves_nothing(self):
        r = self.call("POST", "/api/v1/accounts/?check_only=true", [{"name": "Maybe Co", "type": "Client"}])
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["counts"]["accounts"]["new"], 1)
        self.assertFalse(r.json()["saved"])
        self.assertFalse(Account.objects.filter(title="Maybe Co").exists())

    def test_post_keeps_existing_put_updates(self):
        self.assertEqual(self.call("POST", "/api/v1/accounts/", {"name": "Acme", "type": "Client",
                                                                 "billing_email": "a@x.test"}).status_code, 201)
        r = self.call("POST", "/api/v1/accounts/", {"name": "Acme", "type": "Client", "billing_email": "b@x.test"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["counts"]["accounts"]["unchanged"], 1)
        self.assertEqual(Account.objects.get(title="Acme").billing_email, "a@x.test")
        r = self.call("PUT", "/api/v1/accounts/", {"name": "Acme", "type": "Client", "billing_email": "b@x.test"})
        self.assertEqual(r.json()["counts"]["accounts"]["updated"], 1)
        self.assertEqual(Account.objects.get(title="Acme").billing_email, "b@x.test")

    def test_bulk_rate_deck_update(self):
        self.call("POST", "/api/v1/accounts/", {"name": "Acme", "type": "Client"})
        deck = [{"account": "Acme", "kind": "Buy", "country": c, "rate": "0.01"} for c in ("GB", "FR", "DE", "ES")]
        self.assertEqual(self.call("POST", "/api/v1/rates/", {"rows": deck}).status_code, 201)
        deck[0]["rate"] = "0.009"
        r = self.call("PUT", "/api/v1/rates/", deck)
        self.assertEqual(r.json()["counts"]["rates"]["updated"], 4)
        self.assertEqual(str(BuyRate.objects.get(country__iso2="GB").rate), "0.00900")
        self.assertEqual(self.call("GET", "/api/v1/rates/?kind=buy&country=GB").json()["total"], 1)

    def test_number_ranges_only_on_numbers(self):
        r = self.call("POST", "/api/v1/accounts/", {"rows": [], "number_ranges": RANGES})
        self.assertEqual(r.status_code, 400)

    def test_unknown_columns_and_bad_json(self):
        r = self.call("POST", "/api/v1/accounts/", {"name": "A", "type": "Client", "colour": "red"})
        self.assertEqual(r.status_code, 400)
        self.assertIn("colour", r.json()["error"]["message"])
        r = self.client.post("/api/v1/accounts/", "{nope", content_type="application/json",
                             HTTP_AUTHORIZATION=f"Bearer {self.raw}")
        self.assertEqual(r.json()["error"]["code"], "bad_json")

    def test_only_an_owner_key_sets_up_in_bulk(self):
        member = make_login("noc", self.tenant, role=Profile.ROLE_MEMBER)
        _, raw = SetupKey.issue(tenant=self.tenant, user=member, name="NOC", can_change=True)
        r = self.call("POST", "/api/v1/accounts/", {"name": "A", "type": "Client"}, raw=raw)
        self.assertEqual(r.status_code, 403)
        self.assertEqual(r.json()["error"]["code"], "owner_only")


class Changes(SetupApiBase):
    def setUp(self):
        super().setUp()
        self.acme = Account.objects.create(title="Acme", is_client=True, is_supplier=True)
        self.login = SmppUser.objects.create(account=self.acme, username="acme01", password="old12345",
                                             role=SmppUser.CLIENT)

    def test_patch_connection_password_ips_and_switch_off(self):
        url = f"/api/v1/connections/smpp_user/{self.login.pk}/"
        r = self.call("PATCH", url, {"password": "New12345", "allowed_ips": "203.0.113.10", "enabled": False,
                                     "reason": "Customer asked"})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertNotIn("New12345", r.content.decode())
        self.login.refresh_from_db()
        self.assertEqual(self.login.password, "New12345")
        self.assertEqual(self.login.ip, "203.0.113.10")
        self.assertFalse(self.login.enabled)
        self.assertEqual(ChangeRequest.objects.filter(status=ChangeRequest.APPLIED).count(), 2)
        self.assertTrue(ActivityLog.objects.filter(via="api", action="api.edit_connection").exists())
        self.assertNotIn("New12345", json.dumps(list(ChangeRequest.objects.values_list("params", flat=True))))
        self.assertEqual(self.call("GET", url).json()["enabled"], False)

    def test_bad_values_are_refused(self):
        url = f"/api/v1/connections/smpp_user/{self.login.pk}/"
        r = self.call("PATCH", url, {"allowed_ips": "not-an-ip"})
        self.assertEqual(r.status_code, 400)
        r = self.call("PATCH", url, {"colour": "red"})
        self.assertEqual(r.status_code, 400)

    def test_member_without_edit_rights_sends_it_for_approval(self):
        member = make_login("viewer", self.tenant, role=Profile.ROLE_MEMBER, can_edit=False)
        _, raw = SetupKey.issue(tenant=self.tenant, user=member, name="Viewer", can_change=True)
        r = self.call("POST", "/api/v1/changes/", {"kind": "set_bind_enabled",
                                                   "params": {"bind_type": "smpp_user", "id": self.login.pk,
                                                              "enabled": False}}, raw=raw)
        self.assertEqual(r.status_code, 202)
        self.login.refresh_from_db()
        self.assertTrue(self.login.enabled)
        cid = r.json()["id"]
        self.assertEqual(self.call("GET", f"/api/v1/changes/{cid}/", raw=raw).json()["status"], "pending")
        self.assertEqual(self.call("GET", f"/api/v1/changes/{cid}/").status_code, 404)  # another login's change

    def test_give_a_supplier_a_route_plan(self):
        cust = Customer.objects.create(account=self.acme)
        plan = RoutePlan.objects.create(title="Premium")
        r = self.call("POST", "/api/v1/changes/", {"kind": "set_route_plan",
                                                   "params": {"id": self.acme.pk, "plan_id": plan.pk}})
        self.assertEqual(r.status_code, 200, r.content)
        cust.refresh_from_db()
        self.assertEqual(cust.route_plan, plan)
        r = self.call("POST", "/api/v1/changes/", {"kind": "set_route_plan",
                                                   "params": {"id": self.acme.pk, "plan_id": plan.pk}})
        self.assertEqual(r.json()["status"], "unchanged")
        self.assertEqual(self.call("GET", "/api/v1/changes/").json()["total"], 1)

    def test_ai_help_never_proposes_route_plan_moves(self):
        names = propose_tool(Ctx(self.owner))["input_schema"]["properties"]["kind"]["enum"]
        self.assertNotIn("set_route_plan", names)


class Pages(SetupApiBase):
    def test_owner_makes_a_key_shown_once(self):
        self.client.force_login(self.owner)
        r = self.client.post("/settings/api-keys/", {"name": "CRM", "works_as": self.owner.pk, "can_change": "0",
                                                     "allowed_ips": "203.0.113.10"})
        self.assertEqual(r.status_code, 200)
        raw = r.context["new_key"]
        self.assertTrue(raw.startswith("ssk_"))
        self.assertContains(r, raw)
        key = SetupKey.objects.get(name="CRM")
        self.assertFalse(key.can_change)
        self.assertNotContains(self.client.get("/settings/api-keys/"), raw)
        self.assertEqual(self.client.get("/api/v1/", HTTP_AUTHORIZATION=f"Bearer {raw}",
                                         REMOTE_ADDR="203.0.113.10").status_code, 200)
        self.client.post(f"/settings/api-keys/{key.pk}/revoke/")
        self.assertEqual(self.client.get("/api/v1/", HTTP_AUTHORIZATION=f"Bearer {raw}",
                                         REMOTE_ADDR="203.0.113.10").status_code, 401)

    def test_bad_ip_list_is_refused(self):
        self.client.force_login(self.owner)
        r = self.client.post("/settings/api-keys/", {"name": "CRM", "works_as": self.owner.pk, "can_change": "1",
                                                     "allowed_ips": "nonsense"})
        self.assertFalse(SetupKey.objects.filter(name="CRM").exists())
        self.assertIsNone(r.context["new_key"])

    def test_only_the_owner_manages_keys_and_cant_pick_other_portals_logins(self):
        member = make_login("noc", self.tenant, role=Profile.ROLE_MEMBER)
        self.client.force_login(member)
        self.assertEqual(self.client.get("/settings/api-keys/").status_code, 403)
        self.assertEqual(self.client.get("/api/docs/").status_code, 200)
        other = make_portal("Other portal")
        stranger = make_login("stranger", other)
        self.client.force_login(self.owner)
        self.client.post("/settings/api-keys/", {"name": "X", "works_as": stranger.pk, "can_change": "1"})
        self.assertFalse(SetupKey.objects.filter(name="X").exists())

    def test_every_word_on_the_pages_is_explained(self):
        self.client.force_login(self.owner)
        self.assertEqual(missing(self.client.get("/settings/api-keys/").content.decode(), "setup_api"), [])
        self.assertEqual(missing(self.client.get("/api/docs/").content.decode(), "setup_api_docs"), [])

    def test_docs_and_openapi_cover_every_kind(self):
        self.client.force_login(self.owner)
        r = self.client.get("/api/docs/")
        for kind in ("accounts", "smpp_logins", "connections", "endpoints", "billing_groups", "numbers", "rates",
                     "route_plans", "set_route_plan"):
            self.assertContains(r, kind)
        spec = openapi()
        self.assertIn("/api/v1/route-plans/", spec["paths"])
        self.assertIn("put", spec["paths"]["/api/v1/rates/"])
        self.assertEqual(self.call("GET", "/api/v1/openapi.json").status_code, 200)
        fmt = self.call("GET", "/api/v1/format/").json()["kinds"]
        self.assertEqual(len(fmt), 8)
