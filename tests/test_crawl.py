"""Clicks through the whole portal as every kind of login (tests/crawl.py does the walking).

Each test fails with the list of what broke: a server error, a link to a page the login isn't allowed
to open, an odd filter value that crashes a page, a bad IP/port/rate that a form saves, or a page of
one portal that opens for another portal's login.
"""
import logging
import os
from django.conf import settings
import re

from django.contrib.auth.models import User
from django.core.management import call_command
from django.test import TestCase, tag

from core import tenancy
from core.models import Profile, Tenant
from crm.models import Account
from tests.base import make_login
from tests.crawl import Crawler, summarize_crawl_timings

A_ONLY = "Example Wholesale"   # a name that only exists in portal A's demo data
B_ONLY = "Bravo Only Telecom"  # and one that only exists in portal B


@tag("crawl")  # own CI job, run in parallel with the rest
class CrawlTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("demo_data", portal="Crawl A", verbosity=0, stdout=_Null())
        cls.a = Tenant.objects.get(name="Crawl A")
        cls.b = Tenant.objects.create(name="Crawl B", company_name="Crawl B Ltd")
        with tenancy.use_tenant(cls.b):
            Account.objects.create(title=B_ONLY, is_supplier=True, is_client=True)
        with tenancy.use_tenant(cls.a):
            client_acc = Account.objects.filter(is_client=True).first()
        cls.owner = make_login("crawl-owner", cls.a)
        cls.member = make_login("crawl-member", cls.a, role=Profile.ROLE_MEMBER, sections=["sms", "voice"],
                                can_edit=False)
        cls.editor = make_login("crawl-editor", cls.a, role=Profile.ROLE_MEMBER, sections=["sms"], can_edit=True)
        cls.client_login = make_login("crawl-client", cls.a, role=Profile.ROLE_CLIENT, account=client_acc)
        cls.owner_b = make_login("crawl-owner-b", cls.b)
        cls.admin = User.objects.create_superuser("crawl-admin", "admin@example.com", "a-long-platform-pass")
        Profile.objects.filter(user=cls.admin).update(tenant=None, totp_enabled=True, totp_secret="JBSWY3DPEHPK3PXP")

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.crawl_timings = []

    @classmethod
    def tearDownClass(cls):
        try:
            summary = summarize_crawl_timings(cls.crawl_timings)
            print(summary)
            if os.environ.get("GITHUB_STEP_SUMMARY"):
                with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as output:
                    output.write("\n### Crawl timing\n\n```text\n" + summary + "\n```\n")
        finally:
            super().tearDownClass()

    def setUp(self):
        logging.disable(logging.CRITICAL)  # 403/404 pages are expected along the way; keep the output short
        self.addCleanup(logging.disable, logging.NOTSET)

    def crawl(self, user, **kw):
        self.client.force_login(user)
        crawler = Crawler(self.client, per_shape=1, **kw).run()
        roles = {self.owner.pk: "owner", self.member.pk: "member", self.editor.pk: "editor",
                 self.client_login.pk: "client", self.owner_b.pk: "other owner", self.admin.pk: "admin"}
        role = roles[user.pk]
        self.__class__.crawl_timings.extend((role, seconds, url) for seconds, url in crawler.timings)
        return crawler

    def assertClean(self, crawler, min_pages):
        self.assertGreaterEqual(len(crawler.seen), min_pages, "the crawl stopped early:\n" + crawler.report())
        self.assertEqual(crawler.problems, [], "\n" + crawler.report())

    def test_owner_every_page_filter_and_form(self):
        # One walk, three checks: pages and saves, odd filter values, bad settings in forms.
        c = self.crawl(self.owner).fuzz_filters(max_urls=250).fuzz_forms()
        self.assertClean(c, 120)
        self.assertGreater(len(c.saved_forms), 10)

    def test_limited_team_member_sees_only_what_they_can_open(self):
        self.assertClean(self.crawl(self.member).fuzz_filters(max_urls=80), 15)

    def test_team_member_with_edit_rights_in_one_area(self):
        self.assertClean(self.crawl(self.editor), 15)

    def test_client_login_sees_only_what_they_can_open(self):
        self.assertClean(self.crawl(self.client_login).fuzz_filters(max_urls=80), 15)

    def test_platform_admin(self):
        self.assertClean(self.crawl(self.admin).fuzz_filters(max_urls=80), 20)

    def test_portals_cant_open_each_others_pages(self):
        a = self.crawl(self.owner, post_forms=False)
        with_ids = sorted(u for u in a.seen if re.search(r"/\d+(/|\.|$)", u.split("?")[0]))
        self.assertGreater(len(with_ids), 30)
        self.client.force_login(self.owner_b)
        leaks = []
        for url in with_ids:
            r = self.client.get(url)
            raw = (b"".join(r.streaming_content) if r.streaming else r.content) if r.status_code == 200 else b""
            body = raw.decode("utf-8", "replace")
            if r.status_code == 200 and (A_ONLY in body or "text/html" not in r.get("Content-Type", "")):
                leaks.append(url)
        self.assertEqual(leaks, [], "portal B's owner opened portal A's pages")
        # and B's own pages never show A's names
        b = self.crawl(self.owner_b, post_forms=False)
        self.assertClean(b, 60)
        for url in sorted(b.seen):
            r = self.client.get(url)
            body = b"".join(r.streaming_content) if r.streaming else r.content
            if r.status_code == 200 and A_ONLY.encode() in body:
                leaks.append(url)
        self.assertEqual(leaks, [], "portal A's data showed in portal B")


class _Null:
    def write(self, *a, **k):
        pass

    def flush(self):
        pass


class RateCardHelpTests(TestCase):
    def test_input_styles_include_untyped_and_date_fields(self):
        css = (settings.BASE_DIR / "static/css/app.css").read_text()
        rule = next(line for line in css.splitlines() if line.startswith("input:not([type])"))
        for selector in ("input[type=date]", "input[type=time]", "input[type=tel]"):
            self.assertIn(selector, rule)

    def test_rate_card_help_renders_for_supplier(self):
        call_command("demo_data", portal="Rate help", verbosity=0, stdout=_Null())
        tenant = Tenant.objects.get(name="Rate help")
        owner = make_login("rate-help-owner", tenant)
        with tenancy.use_tenant(tenant):
            supplier = Account.objects.filter(is_supplier=True).first()
        self.client.force_login(owner)
        response = self.client.get(f"/accounts/{supplier.pk}/rate-card/?side=in")
        self.assertContains(response, "Money in")
        self.assertContains(response, 'data-tip="The latest published card whose start date has come, used to price SMS now."')
        self.assertNotContains(response, "{{")
