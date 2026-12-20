"""Every field, dropdown option, column header, figure, status, filter and button in the portal is explained.

People have used other switches but not this one, so nothing on screen may be left unexplained. These tests
render every page (as the owner, a client login and the platform admin) and fail with the list of anything
that has no explanation. To fix a failure, add the words to core/help.py (or help_text on the form field).
"""
import inspect
from importlib import import_module

from django import forms
from django.contrib.auth.models import User
from django.core.management import call_command
from django.test import TestCase

from core import help as h
from core import tenancy, totp
from core.models import Profile, Tenant
from tests.base import make_login
from tests.explain_audit import missing

FORM_MODULES = ["crm.views", "sms.views", "sms.rules", "inventory.views", "wholesale.views",
                "core.auth_views", "core.team_views", "monitor.views", "emails.views", "core.platform_views",
                "reconcile.views"]


class ExplanationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("demo_data", portal="Demo Telecom", stdout=open("/dev/null", "w"))
        call_command("demo_wholesale", portal="Demo Telecom", stdout=open("/dev/null", "w"))
        cls.tenant = Tenant.objects.get(name="Demo Telecom")

    def setUp(self):
        self._token = tenancy.activate(self.tenant.pk)
        from crm.models import Account
        from inventory.models import BillingGroup, Number
        self.Account, self.BillingGroup, self.Number = Account, BillingGroup, Number

    def tearDown(self):
        tenancy.deactivate(self._token)

    def check(self, urls, is_client=False, method="get", data=None):
        problems = {}
        for url in urls:
            r = getattr(self.client, method)(url, data or {})
            self.assertEqual(r.status_code, 200, url)
            page = r.resolver_match.url_name
            found = missing(r.content.decode(), page, is_client)
            if found:
                problems[url] = found
        self.assertEqual(problems, {}, "Unexplained on these pages. Add them to core/help.py:\n" +
                         "\n".join(f"{u}: {', '.join(m)}" for u, m in problems.items()))

    def test_every_form_field_has_help_text(self):
        from django.contrib.auth.forms import PasswordChangeForm  # noqa: F401  (help set in security_page)
        from crm.views import PANELS, panel_form
        gaps = []
        owner = make_login("helpowner", self.tenant)
        for name in FORM_MODULES:
            module = import_module(name)
            for cls_name, cls in inspect.getmembers(module, inspect.isclass):
                if not issubclass(cls, forms.BaseForm) or cls.__module__ != name:
                    continue
                try:
                    form = cls()
                except TypeError:
                    form = cls(owner)
                gaps += [f"{name}.{cls_name}.{f}" for f, field in form.fields.items()
                         if not field.help_text and not field.widget.is_hidden]
        for kind in PANELS:
            gaps += [f"panel {kind}.{f}" for f, field in panel_form(kind)().fields.items() if not field.help_text]
        self.assertEqual(gaps, [], "Form fields without help_text")

    def test_owner_pages(self):
        self.client.force_login(make_login("owner1", self.tenant))
        sup = self.Account.objects.filter(is_supplier=True).first()
        cli = self.Account.objects.filter(is_client=True).first()
        cust = self.Account.objects.filter(wholesale_customer__isnull=False).first()
        vend = self.Account.objects.filter(wholesale_vendor__isnull=False).first()
        group = self.BillingGroup.objects.first()
        urls = ["/", "/suppliers/", "/clients/", "/accounts/new/", f"/accounts/{sup.pk}/edit/", "/binds/",
                "/billing-groups/", "/billing-groups/new/", f"/billing-groups/{group.pk}/edit/",
                "/numbers/", "/numbers/add/", "/numbers/allocate/",
                "/sms/records/", "/sms/ticker/", "/sms/stats/", "/sms/stats/?by=day", "/sms/stats/?by=bind",
                "/sms/blocking/", "/voice/cdrs/", "/voice/stats/", "/voice/stats/?by=group",
                "/wholesale/", "/wholesale/messages/", "/wholesale/quality/", "/wholesale/routes/",
                "/wholesale/networks/", f"/wholesale/accounts/{cust.pk}/", f"/wholesale/accounts/{vend.pk}/",
                f"/wholesale/accounts/{sup.pk}/", "/codes/", "/codes/?q=busy", "/team/", "/team/new/", "/settings/", "/settings/alerts/", "/account/security/"]
        for acc in (sup, cli):
            urls += [f"/accounts/{acc.pk}/?tab={t}" for t in
                     ("connections", "details", "groups", "numbers", "statement", "users", "voice")]
        from crm.views import PANELS
        urls += [f"/accounts/{cust.pk}/{kind}/new/" for kind in PANELS]
        self.check(urls)

    def test_voice_pages_explain_their_headings_and_controls(self):
        self.client.force_login(make_login("voicehelp", self.tenant))
        self.check(["/voice/cdrs/", "/voice/stats/", "/voice/margins/", "/voice/menus/",
                    "/voice/voicemail/", "/wholesale/routes/?voice=1"])
        for url in ("/voice/cdrs/", "/voice/stats/"):
            response = self.client.get(url)
            self.assertContains(response, "Money in")
            self.assertContains(response, "Money out")
            self.assertContains(response, '<th class="num">Money in</th>', html=False)
            self.assertContains(response, '<th class="num">Money out ', html=False)
            self.assertContains(response, 'data-tip="What the switch pays Clients for these calls."', html=False)

    def test_voice_trunk_choices_have_plain_labels_and_help(self):
        from crm.views import panel_form

        incoming = panel_form("origination-ip")()
        outgoing = panel_form("termination-ip")()
        self.assertEqual(list(incoming.fields["ip_type"].choices),
                         [("B", "Number dialled"), ("A", "Caller's number")])
        for form, names in ((incoming, ("ip_type", "strip_prefix", "number_format", "country")),
                            (outgoing, ("tech_prefix", "number_format", "caller_id_format", "transport"))):
            for name in names:
                self.assertTrue(form.fields[name].help_text, name)

    def test_number_actions(self):
        self.client.force_login(make_login("owner2", self.tenant))
        ids = list(self.Number.objects.values_list("pk", flat=True)[:3])
        for action in ("allocate", "move", "unallocate", "delete"):
            r = self.client.post("/numbers/bulk/", {"action": action, "ids": ids})
            if r.status_code == 200:
                found = missing(r.content.decode(), r.resolver_match.url_name)
                self.assertEqual(found, [], f"numbers {action}")

    def test_client_portal_pages(self):
        cli = self.Account.objects.filter(is_client=True).first()
        u = make_login("clientlogin", self.tenant, role=Profile.ROLE_CLIENT, account=cli)
        self.client.force_login(u)
        self.check(["/", "/numbers/", "/sms/records/", "/voice/cdrs/", "/statements/", "/statements/?by=day",
                    "/statements/?by=number", "/account/security/"], is_client=True)

    def test_platform_admin_pages(self):
        admin = User.objects.create_superuser("platform", "p@example.com", "a-long-platform-pass")
        p = admin.profile
        p.totp_secret, p.totp_enabled = totp.new_secret(), True
        p.save()
        self.client.force_login(admin)
        from core.models import ServiceBeat, SystemEvent
        from django.utils import timezone
        ServiceBeat.objects.create(name="worker", last_beat=timezone.now(), started_at=timezone.now())
        ServiceBeat.objects.create(name="smpp", last_beat=timezone.now() - timezone.timedelta(hours=1))
        SystemEvent.objects.create(source="smpp", message="Bind refused", level="warning", tenant=self.tenant)
        SystemEvent.objects.create(source="web", message="Page crashed", detail="Traceback ...")
        self.check(["/platform/", "/platform/portals/", f"/platform/{self.tenant.pk}/", f"/platform/{self.tenant.pk}/activity/",
                    f"/platform/{self.tenant.pk}/activity/?period=today", "/platform/?period=30d&sort=name", "/platform/binds/",
                    "/platform/binds/?state=down", "/platform/errors/", "/platform/runbook/", "/platform/alerts/", "/platform/email/", "/platform/lists/"])

    def test_signed_out_pages(self):
        self.check(["/login/", "/password/forgot/"])

    def test_lookups_ignore_case_currency_and_counts(self):
        self.assertEqual(h.term("Due in (GBP)"), h.GLOSSARY["due_in"])
        self.assertEqual(h.term("due IN"), h.GLOSSARY["due_in"])
        self.assertTrue(h.term("Sent 02 Dec"))
        self.assertTrue(h.button("+ New supplier →"))
        self.assertTrue(h.button("Export 1,234 to CSV"))
        self.assertIsNone(h.term("Something nobody wrote"))

    def test_help_script_is_served_and_cached(self):
        self.client.force_login(make_login("owner3", self.tenant))
        body, version = h.ui_payload()
        r = self.client.get(f"/help.js?v={version}")
        self.assertEqual(r.status_code, 200)
        self.assertIn("immutable", r["Cache-Control"])
        self.assertTrue(r.content.decode().startswith("window.HELP="))
        self.assertContains(self.client.get("/"), f"/help.js?v={version}")

    def test_form_fields_carry_their_help_for_hand_made_layouts(self):
        self.client.force_login(make_login("owner4", self.tenant))
        r = self.client.get("/billing-groups/new/")
        self.assertContains(r, 'data-help="Tick to keep recording traffic')
