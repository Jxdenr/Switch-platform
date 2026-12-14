from django.test import TestCase, override_settings


@override_settings(DEBUG=False)
class ErrorPageTests(TestCase):
    def test_unknown_address_shows_not_found_to_a_logged_out_visitor(self):
        # The 404 page uses the shared layout; it used to crash (500) for a
        # visitor who isn't signed in because the user menu read user.email.
        r = self.client.get("/no-such-page/")
        self.assertEqual(r.status_code, 404)
        self.assertContains(r, "We couldn't find that page", status_code=404)
        self.assertNotContains(r, "Password and two-factor", status_code=404)
