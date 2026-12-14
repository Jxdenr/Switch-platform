"""Claude connector: sign-in (OAuth with PKCE), portal isolation, what each login gets, and that
nothing changes until a prepared change or import is confirmed."""
import base64
import hashlib
import json
from urllib.parse import parse_qs, urlparse

from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from assistant.changes import propose_tool
from assistant.models import ChangeRequest
from assistant.tools import Ctx
from connector.models import Grant
from core import tenancy
from core.models import ActivityLog, Profile, Tenant
from crm.models import Account, ClientSmsc, SmppUser
from inventory.models import Number
from tests.base import PortalMixin, make_login, make_portal
from tests.explain_audit import missing

CALLBACK = "https://claude.ai/api/mcp/auth_callback"
VERIFIER = "v" * 64
CHALLENGE = base64.urlsafe_b64encode(hashlib.sha256(VERIFIER.encode()).digest()).rstrip(b"=").decode()


class ConnectorTests(PortalMixin, TestCase):
    def setUp(self):
        call_command("seed_lookups", verbosity=0)
        self.owner = make_login("owner", self.tenant)
        self.mmd = Account.objects.create(title="MMD", is_supplier=True)
        self.login = SmppUser.objects.create(account=self.mmd, username="Konek123", password="Konek12*",
                                             role=SmppUser.SUPPLIER)

    # --- helpers ------------------------------------------------------------------------------

    def register(self):
        r = self.client.post("/oauth/register", json.dumps({"client_name": "Claude", "redirect_uris": [CALLBACK]}),
                             content_type="application/json")
        self.assertEqual(r.status_code, 201, r.content)
        return r.json()["client_id"]

    def authorize(self, user, client_id, verifier=VERIFIER):
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        q = {"response_type": "code", "client_id": client_id, "redirect_uri": CALLBACK, "state": "xyz",
             "code_challenge": challenge, "code_challenge_method": "S256", "scope": "switch"}
        self.client.force_login(user)
        page = self.client.get("/oauth/authorize", q)
        self.assertEqual(page.status_code, 200)
        r = self.client.post("/oauth/authorize", {**q, "action": "allow"})
        self.assertEqual(r.status_code, 302)
        back = urlparse(r["Location"])
        self.assertEqual(f"{back.scheme}://{back.netloc}{back.path}", CALLBACK)
        qs = parse_qs(back.query)
        self.assertEqual(qs["state"], ["xyz"])
        self.client.logout()
        return qs["code"][0]

    def connect(self, user):
        cid = self.register()
        code = self.authorize(user, cid)
        r = self.client.post("/oauth/token", {"grant_type": "authorization_code", "code": code, "client_id": cid,
                                              "redirect_uri": CALLBACK, "code_verifier": VERIFIER})
        self.assertEqual(r.status_code, 200, r.content)
        return r.json()

    def rpc(self, token, method, params=None, **extra):
        r = self.client.post("/mcp", json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}),
                             content_type="application/json", HTTP_AUTHORIZATION=f"Bearer {token}", **extra)
        return r

    def call(self, token, name, **args):
        r = self.rpc(token, "tools/call", {"name": name, "arguments": args})
        self.assertEqual(r.status_code, 200, r.content)
        res = r.json()["result"]
        return res["structuredContent"], res["isError"]

    def tool_names(self, token):
        return {t["name"] for t in self.rpc(token, "tools/list").json()["result"]["tools"]}

    # --- sign-in ------------------------------------------------------------------------------

    def test_discovery_starts_with_401_and_metadata(self):
        r = self.client.post("/mcp", "{}", content_type="application/json")
        self.assertEqual(r.status_code, 401)
        self.assertIn('resource_metadata="http://testserver/.well-known/oauth-protected-resource"',
                      r["WWW-Authenticate"])
        pr = self.client.get("/.well-known/oauth-protected-resource").json()
        self.assertEqual(pr["resource"], "http://testserver/mcp")
        self.assertEqual(pr["authorization_servers"], ["http://testserver"])
        self.assertEqual(self.client.get("/.well-known/oauth-protected-resource/mcp").status_code, 200)
        asm = self.client.get("/.well-known/oauth-authorization-server").json()
        self.assertEqual(asm["code_challenge_methods_supported"], ["S256"])
        self.assertIn("none", asm["token_endpoint_auth_methods_supported"])
        self.assertTrue(asm["registration_endpoint"].endswith("/oauth/register"))

    def test_only_claude_or_loopback_redirects_can_register(self):
        bad = self.client.post("/oauth/register", json.dumps({"redirect_uris": ["https://evil.example/cb"]}),
                               content_type="application/json")
        self.assertEqual(bad.status_code, 400)
        ok = self.client.post("/oauth/register", json.dumps({"redirect_uris": ["http://localhost/callback"]}),
                              content_type="application/json")
        self.assertEqual(ok.status_code, 201)
        # Claude Code comes back on any port
        cid = ok.json()["client_id"]
        self.client.force_login(self.owner)
        r = self.client.get("/oauth/authorize", {"response_type": "code", "client_id": cid,
                                                 "redirect_uri": "http://localhost:51234/callback",
                                                 "code_challenge": CHALLENGE, "code_challenge_method": "S256"})
        self.assertContains(r, "Claude Code")

    def test_signed_out_person_is_sent_to_sign_in_first(self):
        cid = self.register()
        r = self.client.get("/oauth/authorize", {"response_type": "code", "client_id": cid, "redirect_uri": CALLBACK,
                                                 "code_challenge": CHALLENGE, "code_challenge_method": "S256"})
        self.assertEqual(r.status_code, 302)
        self.assertIn("/login/", r["Location"])

    def test_pkce_code_reuse_and_refresh_rotation(self):
        cid = self.register()
        code = self.authorize(self.owner, cid)
        wrong = self.client.post("/oauth/token", {"grant_type": "authorization_code", "code": code,
                                                  "client_id": cid, "code_verifier": "w" * 64})
        self.assertEqual(wrong.json()["error"], "invalid_grant")
        # A code is spent by any attempt, so a stolen code can't be tried twice.
        again = self.client.post("/oauth/token", {"grant_type": "authorization_code", "code": code,
                                                  "client_id": cid, "code_verifier": VERIFIER})
        self.assertEqual(again.json()["error"], "invalid_grant")

        tok = self.connect(self.owner)
        r1 = self.client.post("/oauth/token", {"grant_type": "refresh_token", "refresh_token": tok["refresh_token"]})
        self.assertEqual(r1.status_code, 200)
        new = r1.json()
        self.assertNotEqual(new["refresh_token"], tok["refresh_token"])
        self.assertEqual(self.rpc(new["access_token"], "ping").status_code, 200)
        # The old refresh token used again: treat as stolen and end the connection.
        r2 = self.client.post("/oauth/token", {"grant_type": "refresh_token", "refresh_token": tok["refresh_token"]})
        self.assertEqual(r2.json()["error"], "invalid_grant")
        self.assertEqual(self.rpc(new["access_token"], "ping").status_code, 401)

    def test_initialize_and_bad_token(self):
        tok = self.connect(self.owner)["access_token"]
        r = self.rpc(tok, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                         "clientInfo": {"name": "claude", "version": "1"}})
        res = r.json()["result"]
        self.assertEqual(res["protocolVersion"], "2025-06-18")
        self.assertIn("information, never", res["instructions"])
        note = self.client.post("/mcp", json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
                                content_type="application/json", HTTP_AUTHORIZATION=f"Bearer {tok}")
        self.assertEqual(note.status_code, 202)
        self.assertEqual(self.rpc("swa_madeup", "ping").status_code, 401)

    # --- isolation and rights -----------------------------------------------------------------

    def test_only_this_portal_is_visible(self):
        other = make_portal("Other")
        with tenancy.use_tenant(other):
            Account.objects.create(title="Secret Telco", is_supplier=True)
        tok = self.connect(self.owner)["access_token"]
        res, err = self.call(tok, "find_accounts", query="")
        self.assertFalse(err)
        names = [a["name"] for a in res["accounts"]]
        self.assertIn("MMD", names)
        self.assertNotIn("Secret Telco", names)

    def test_each_login_gets_its_own_tools(self):
        owner_tools = self.tool_names(self.connect(self.owner)["access_token"])
        self.assertTrue({"prepare_import", "confirm_import", "prepare_change", "list_billing_groups"} <= owner_tools)
        sms_only = make_login("smsonly", self.tenant, role=Profile.ROLE_MEMBER, sections=["sms"])
        member_tools = self.tool_names(self.connect(sms_only)["access_token"])
        self.assertNotIn("prepare_import", member_tools)
        self.assertNotIn("list_billing_groups", member_tools)
        self.assertIn("find_inbound_sms", member_tools)
        client_acc = Account.objects.create(title="Dream", is_client=True)
        client = make_login("dream", self.tenant, role=Profile.ROLE_CLIENT, account=client_acc)
        tok = self.connect(client)["access_token"]
        self.assertNotIn("prepare_import", self.tool_names(tok))
        res, _ = self.call(tok, "find_accounts")
        self.assertEqual([a["name"] for a in res["accounts"]], ["Dream"])

    def test_switched_off_portal_and_ip_lock_refuse(self):
        tok = self.connect(self.owner)["access_token"]
        Tenant.objects.filter(pk=self.tenant.pk).update(claude_connector=False)
        self.assertEqual(self.rpc(tok, "ping").status_code, 403)
        Tenant.objects.filter(pk=self.tenant.pk).update(claude_connector=True)
        Profile.objects.filter(user=self.owner).update(allowed_ips="203.0.113.5")
        r = self.rpc(tok, "ping", REMOTE_ADDR="160.79.104.10")
        self.assertEqual(r.status_code, 403)
        self.assertIn("160.79.104.0/21", r.json()["error_description"])
        Profile.objects.filter(user=self.owner).update(allowed_ips="203.0.113.5, 160.79.104.0/21")
        self.assertEqual(self.rpc(tok, "ping", REMOTE_ADDR="160.79.104.10").status_code, 200)

    def test_platform_admin_cannot_connect(self):
        from django.contrib.auth.models import User
        admin = User.objects.create_superuser("root", "root@example.com", "x-12345678")
        cid = self.register()
        self.client.force_login(admin)
        r = self.client.get("/oauth/authorize", {"response_type": "code", "client_id": cid, "redirect_uri": CALLBACK,
                                                 "code_challenge": CHALLENGE, "code_challenge_method": "S256"})
        self.assertIn(r.status_code, (302, 403))
        self.assertFalse(Grant.objects.exists())

    # --- changes need a yes -------------------------------------------------------------------

    def test_wrong_system_id_is_fixed_only_after_confirm(self):
        tok = self.connect(self.owner)["access_token"]
        res, err = self.call(tok, "prepare_change", kind="edit_connection",
                             params={"bind_type": "smpp_user", "id": self.login.pk,
                                     "set": {"username": "MMD01", "password": "newpass1"}},
                             reason="They bound with the wrong System ID", source="WhatsApp from Oksana at MMD")
        self.assertFalse(err, res)
        self.assertIn("Konek123", res["summary"])
        self.assertNotIn("newpass1", res["summary"], "passwords are never shown back")
        self.assertNotIn("newpass1", json.dumps(res), "passwords are never sent back to Claude")
        self.login.refresh_from_db()
        self.assertEqual(self.login.username, "Konek123", "prepare must change nothing")

        res, err = self.call(tok, "confirm_change", change_id=res["change_id"])
        self.assertFalse(err, res)
        self.login.refresh_from_db()
        self.assertEqual((self.login.username, self.login.password), ("MMD01", "newpass1"))
        entry = ActivityLog.objects.filter(via="connector", action="connector.edit_connection").get()
        self.assertEqual(entry.detail["source"], "WhatsApp from Oksana at MMD")

    def test_login_names_stay_unique_across_portals(self):
        other = make_portal("Other")
        with tenancy.use_tenant(other):
            acc = Account.objects.create(title="X", is_supplier=True)
            SmppUser.objects.create(account=acc, username="taken01", password="p", role=SmppUser.SUPPLIER)
        tok = self.connect(self.owner)["access_token"]
        res, err = self.call(tok, "prepare_change", kind="edit_connection",
                             params={"bind_type": "smpp_user", "id": self.login.pk, "set": {"username": "taken01"}})
        self.assertTrue(err)
        self.assertIn("already used", res["error"])

    def test_member_without_edit_rights_sends_it_to_the_owner(self):
        viewer = make_login("viewer", self.tenant, role=Profile.ROLE_MEMBER, can_edit=False)
        tok = self.connect(viewer)["access_token"]
        res, err = self.call(tok, "prepare_change", kind="set_bind_enabled",
                             params={"bind_type": "smpp_user", "id": self.login.pk, "enabled": False})
        self.assertFalse(err, res)
        self.assertFalse(res["you_can_confirm"])
        res, err = self.call(tok, "confirm_change", change_id=res["change_id"])
        self.assertFalse(res["done"])
        self.login.refresh_from_db()
        self.assertTrue(self.login.enabled)

    def test_in_portal_ai_help_does_not_get_connection_edits(self):
        names = propose_tool(Ctx(self.owner))["input_schema"]["properties"]["kind"]["enum"]
        self.assertNotIn("edit_connection", names)

    # --- imports ------------------------------------------------------------------------------

    def test_onboarding_import_checks_then_confirms(self):
        tok = self.connect(self.owner)["access_token"]
        res, err = self.call(
            tok, "prepare_import", source="Dream SMS email",
            rows={"accounts": [{"name": "Dream SMS", "type": "Client"}, {"name": "Core", "type": "Supplier"}],
                  "smpp_logins": [{"account": "Dream SMS", "username": "Konekta7", "password": "Mkmahir7",
                                   "ip": "192.3.195.126"}],
                  "connections": [{"account": "Dream SMS", "host": "192.3.195.126", "port": 2775,
                                   "username": "konekta", "password": "pw123456",
                                   "use": "Client SMSC (we send them their SMS)", "tps": 10}],
                  "billing_groups": [{"supplier": "Core", "title": "UK Mobile", "country": "GB",
                                      "rate_in": "0.01", "rate_out": "0.005"}]},
            number_ranges=[{"from": "447700900100", "to": "447700900109", "billing_group": "UK Mobile",
                            "client": "Dream SMS"}])
        self.assertFalse(err, res)
        self.assertEqual(res["check"]["problem_total"], 0, res["check"]["problems"])
        self.assertFalse(Account.objects.filter(title="Dream SMS").exists(), "a check must save nothing")

        res, err = self.call(tok, "confirm_import", import_id=res["import_id"])
        self.assertFalse(err, res)
        self.assertTrue(SmppUser.objects.filter(username="Konekta7", ip="192.3.195.126").exists())
        cs = ClientSmsc.objects.get(account__title="Dream SMS")
        self.assertFalse(cs.enabled, "imported connections start switched off")
        self.assertEqual(Number.objects.filter(billing_group__title="UK Mobile").count(), 10)
        self.assertTrue(ActivityLog.objects.filter(via="connector", action="import.run").exists())
        res, err = self.call(tok, "confirm_import", import_id=1 + 10 ** 6)
        self.assertTrue(err)

    def test_import_is_owner_only(self):
        member = make_login("member", self.tenant, role=Profile.ROLE_MEMBER)
        tok = self.connect(member)["access_token"]
        res, err = self.call(tok, "prepare_import", rows={"accounts": [{"name": "A", "type": "Client"}]})
        self.assertTrue(err)

    # --- the portal page ----------------------------------------------------------------------

    def test_page_explains_itself_and_owner_can_switch_off_and_disconnect(self):
        self.connect(self.owner)
        self.client.force_login(self.owner)
        r = self.client.get("/claude/")
        self.assertContains(r, "http://testserver/mcp")
        self.assertEqual(missing(r.content.decode(), "claude_connector"), [])
        g = Grant.objects.get()
        self.client.post(f"/claude/{g.pk}/disconnect/")
        g.refresh_from_db()
        self.assertIsNotNone(g.revoked_at)
        self.client.post("/claude/switch/", {"on": "0"})
        self.tenant.refresh_from_db()
        self.assertFalse(self.tenant.claude_connector)

    def test_terms_redirect_keeps_the_whole_sign_in_link(self):
        u = make_login("newbie", self.tenant, terms_version="")
        cid = self.register()
        self.client.force_login(u)
        r = self.client.get("/oauth/authorize", {"response_type": "code", "client_id": cid, "redirect_uri": CALLBACK,
                                                 "code_challenge": CHALLENGE, "code_challenge_method": "S256"})
        self.assertEqual(r.status_code, 302)
        nxt = parse_qs(urlparse(r["Location"]).query)["next"][0]
        self.assertIn("code_challenge_method=S256", nxt)

    # --- privacy: read-only connections and portals, private data hidden by default -----------

    def test_read_only_chosen_on_allow_page(self):
        cid = self.register()
        self.client.force_login(self.owner)
        r = self.client.post("/oauth/authorize", {"response_type": "code", "client_id": cid, "redirect_uri": CALLBACK,
                                                  "code_challenge": CHALLENGE, "code_challenge_method": "S256",
                                                  "action": "allow", "read_only": "1"})
        code = parse_qs(urlparse(r["Location"]).query)["code"][0]
        tok = self.client.post("/oauth/token", {"grant_type": "authorization_code", "code": code, "client_id": cid,
                                                "code_verifier": "v" * 64}).json()["access_token"]
        names = self.tool_names(tok)
        self.assertIn("find_accounts", names)
        self.assertFalse(names & {"prepare_change", "confirm_change", "prepare_import", "confirm_import"})
        res, err = self.call(tok, "prepare_change", kind="set_bind_enabled",
                             params={"bind_type": "smpp_user", "id": self.login.pk, "enabled": False})
        self.assertTrue(err)

    def test_portal_wide_read_only(self):
        tok = self.connect(self.owner)["access_token"]
        Tenant.objects.filter(pk=self.tenant.pk).update(claude_read_only=True)
        self.assertNotIn("confirm_change", self.tool_names(tok))

    def test_numbers_and_text_hidden_unless_portal_allows(self):
        from sms.models import Message
        Message.objects.create(source="447911123456", destination="447700900100", body="Your code is 1234 hi", received_at=timezone.now(),
                               supplier=self.mmd)
        tok = self.connect(self.owner)["access_token"]
        res, _ = self.call(tok, "find_inbound_sms", number="447911123456", hours=48)
        m = res["messages"][0]
        self.assertEqual(m["from"], "4479******56")
        self.assertNotIn("code is", m["text_outside_data"])
        Tenant.objects.filter(pk=self.tenant.pk).update(claude_private_data=True)
        res, _ = self.call(tok, "find_inbound_sms", number="447911123456", hours=48)
        self.assertEqual(res["messages"][0]["from"], "447911123456")

    def test_passwords_never_come_back(self):
        tok = self.connect(self.owner)["access_token"]
        for name, args in [("list_binds", {}), ("get_account", {"account_id": self.mmd.pk})]:
            res, err = self.call(tok, name, **args)
            self.assertFalse(err, res)
            self.assertNotIn("Konek12*", json.dumps(res))
