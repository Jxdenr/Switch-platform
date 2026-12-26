"""Find anything: the top search box finds numbers, billing groups, suppliers and clients, only in
the signed-in user's own portal and only in the areas their login can open."""
from core.models import Profile
from tests.base import make_login
from tests.test_portals import Base


class FindAnything(Base):
    def groups(self, q):
        r = self.client.get("/search/", {"q": q, "format": "json"})
        self.assertEqual(r.status_code, 200)
        return {g["key"]: g for g in r.json()["groups"]}

    def labels(self, g):
        return [r["label"] for r in g["rows"]]

    def test_box_says_find_anything_and_opens_search(self):
        self.client.force_login(self.owner_a)
        html = self.client.get("/").content.decode()
        self.assertIn('action="/search/"', html)
        self.assertIn('placeholder="Find anything…"', html)
        self.assertNotIn("Find a number…", html)

    def test_owner_finds_every_kind(self):
        self.client.force_login(self.owner_a)
        self.assertEqual(self.labels(self.groups("alpha")["suppliers"]), ["Alpha Supplier"])
        self.assertEqual(self.labels(self.groups("alpha")["clients"]), ["Alpha Client"])
        self.assertEqual(self.labels(self.groups("alpha uk")["groups"]), ["Alpha UK"])
        self.assertIn("groups", self.groups("united kingdom"))  # by country
        nums = self.groups("+44 7700 900 10")["numbers"]
        self.assertEqual(nums["total"], 3)
        self.assertEqual(nums["rows"][0]["label"], "+447700900100")
        self.assertIn("Allocated", nums["rows"][0]["sub"])
        self.assertEqual(self.groups("alpha")["suppliers"]["rows"][0]["url"], f"/accounts/{self.wa['sup'].pk}/")

    def test_never_finds_another_portals_records(self):
        self.client.force_login(self.owner_a)
        self.assertEqual(self.groups("bravo"), {})
        self.assertEqual(self.groups("447700900200"), {})
        self.assertNotIn("Bravo", self.client.get("/search/", {"q": "bravo"}).content.decode())

    def test_team_member_only_sees_their_areas(self):
        m = make_login("m-a", self.a, role=Profile.ROLE_MEMBER, sections=["customers"])
        self.client.force_login(m)
        self.assertEqual(set(self.groups("alpha")), {"suppliers", "clients"})
        self.assertEqual(self.groups("4477009001"), {})
        m.profile.sections = ["numbers"]
        m.profile.save()
        self.assertEqual(set(self.groups("alpha")), {"groups"})
        self.assertEqual(set(self.groups("4477009001")), {"numbers"})

    def test_client_login_only_finds_its_own_numbers(self):
        c = make_login("c-a", self.a, role=Profile.ROLE_CLIENT, account=self.wa["cli"])
        self.client.force_login(c)
        self.assertEqual(self.groups("alpha"), {})
        g = self.groups("4477009001")
        self.assertEqual(set(g), {"numbers"})
        self.assertEqual(g["numbers"]["total"], 3)
        self.assertNotIn("Supplier", str(g))  # clients never see who supplies their numbers

    def test_results_page_and_empty_state(self):
        self.client.force_login(self.owner_a)
        html = self.client.get("/search/", {"q": "alpha"}).content.decode()
        self.assertIn("Alpha Supplier", html)
        self.assertIn("Alpha Client", html)
        html = self.client.get("/search/", {"q": "zzzz"}).content.decode()
        self.assertIn("Nothing matches", html)

    def test_platform_admin_is_sent_to_platform(self):
        from django.contrib.auth.models import User
        admin = User.objects.create_superuser("root", "root@example.com", "pass-12345678")
        self.client.force_login(admin)
        self.assertEqual(self.client.get("/search/", {"q": "alpha"}).status_code, 302)

    def test_dashboard_search_accepts_unicode_digits(self):
        from core import tenancy
        from inventory import services

        with tenancy.use_tenant(self.a):
            services.add_numbers(self.wa["group"], ["447700900123"])
        self.client.force_login(self.owner_a)
        arabic = self.groups("٤٤٧٧٠٠٩٠٠١٢٣")["numbers"]
        self.assertIn("+447700900123", self.labels(arabic))
        formatted = self.groups("+44 7700 9")["numbers"]
        self.assertIn("+447700900123", self.labels(formatted))
