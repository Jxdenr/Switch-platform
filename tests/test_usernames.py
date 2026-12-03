"""Short sign-in usernames: chosen on the Security page, any capitals when signing in, email still works."""
from io import StringIO

from django.contrib.auth.models import User
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase

from tests.base import PortalMixin, make_login


class UsernameTests(PortalMixin, TestCase):
    def setUp(self):
        self.u = make_login("jaden", self.tenant)
        User.objects.filter(pk=self.u.pk).update(username="jaden@example.com", email="jaden@example.com")
        self.u.refresh_from_db()

    def sign_in(self, name, password="pass-12345678"):
        self.client.logout()
        return self.client.post("/login/", {"username": name, "password": password})

    def test_pick_a_username_then_sign_in_with_it_or_the_email(self):
        self.client.force_login(self.u)
        r = self.client.post("/account/security/", {"action": "username", "username": "Konektapanel"})
        self.assertEqual(r.status_code, 302)
        self.u.refresh_from_db()
        self.assertEqual(self.u.username, "Konektapanel")
        for name in ("Konektapanel", "konektapanel", "jaden@example.com"):
            r = self.sign_in(name)
            self.assertEqual(r.status_code, 302, name)
            self.assertNotIn("/login", r.url, name)
        self.assertEqual(self.sign_in("Konektapanel", "wrong-password").status_code, 200)

    def test_taken_or_badly_formed_usernames_are_refused(self):
        other = make_login("Taken", self.tenant)
        self.client.force_login(self.u)
        for bad in ("taken", "ab", "has space", "me@there", "x" * 31):
            r = self.client.post("/account/security/", {"action": "username", "username": bad})
            self.assertEqual(r.status_code, 200, bad)
        self.u.refresh_from_db()
        self.assertEqual(self.u.username, "jaden@example.com")
        self.assertTrue(other.pk)

    def test_create_portal_can_set_the_username(self):
        out = StringIO()
        call_command("create_portal", "Lab", "lab@example.test", username="Testcopy", stdout=out)
        self.assertTrue(User.objects.filter(username="Testcopy", email="lab@example.test").exists())
        with self.assertRaisesMessage(CommandError, "already taken"):
            call_command("create_portal", "Lab", "lab2@example.test", username="testcopy", stdout=StringIO())
