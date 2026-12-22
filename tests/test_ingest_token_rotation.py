"""Receivers accept the previous ingest token while a rotation is under way (issue #313)."""
import base64

from django.test import SimpleTestCase, TestCase, override_settings

from core import ingest_token

NEW, OLD = "n" * 32, "o" * 32


def basic(user, token):
    return "Basic " + base64.b64encode(f"{user}:{token}".encode()).decode()


class Tokens(SimpleTestCase):
    @override_settings(INGEST_TOKEN=NEW, INGEST_TOKEN_PREVIOUS="")
    def test_only_current_token_without_rotation(self):
        self.assertTrue(ingest_token.accepted(NEW))
        self.assertFalse(ingest_token.accepted(OLD))
        self.assertFalse(ingest_token.accepted(""))
        self.assertFalse(ingest_token.accepted(None))

    @override_settings(INGEST_TOKEN=NEW, INGEST_TOKEN_PREVIOUS=OLD)
    def test_previous_accepted_during_rotation(self):
        self.assertTrue(ingest_token.accepted(NEW))
        self.assertTrue(ingest_token.accepted(OLD))
        self.assertFalse(ingest_token.accepted("x" * 32))

    @override_settings(INGEST_TOKEN=NEW, INGEST_TOKEN_PREVIOUS="")
    def test_empty_previous_never_matches_empty_credential(self):
        self.assertFalse(ingest_token.accepted(""))
        self.assertFalse(ingest_token.basic_accepted(basic("cdr", "")))

    @override_settings(INGEST_TOKEN=NEW, INGEST_TOKEN_PREVIOUS=OLD)
    def test_basic_auth(self):
        self.assertTrue(ingest_token.basic_accepted(basic("cdr", NEW)))
        self.assertTrue(ingest_token.basic_accepted(basic("cdr", OLD)))
        self.assertFalse(ingest_token.basic_accepted(basic("other", NEW)))
        self.assertFalse(ingest_token.basic_accepted("Basic !!!notbase64"))
        self.assertFalse(ingest_token.basic_accepted("Bearer " + NEW))
        self.assertFalse(ingest_token.basic_accepted(basic("cdr", "wrong")))


@override_settings(INGEST_TOKEN=NEW, INGEST_TOKEN_PREVIOUS=OLD)
class Endpoints(TestCase):
    def test_cdr_ingest_takes_old_and_new_and_refuses_wrong(self):
        for header, code in ((basic("cdr", OLD), 400), (basic("cdr", NEW), 400), (basic("cdr", "bad"), 403)):
            with self.subTest(code=code):
                r = self.client.post("/ingest/freeswitch/", "not json", content_type="application/json",
                                     HTTP_AUTHORIZATION=header)
                self.assertEqual(r.status_code, code)  # 400 = past the token check, the body is bad

    def test_query_token_on_cdr_ingest(self):
        self.assertEqual(self.client.post(f"/ingest/freeswitch/?token={OLD}", "x",
                                          content_type="application/json").status_code, 400)
        self.assertEqual(self.client.post("/ingest/freeswitch/?token=bad", "x",
                                          content_type="application/json").status_code, 403)

    def test_jasmin_ingest_refuses_wrong_token(self):
        self.assertEqual(self.client.post("/ingest/jasmin/?token=bad", {}).status_code, 403)

    def test_jasmin_and_voice_requests_accept_old_token(self):
        from unittest.mock import patch
        with patch("sms.views.ingest_token.accepted", wraps=ingest_token.accepted) as seen:
            r = self.client.post(f"/ingest/jasmin/?token={OLD}", {})
        self.assertNotEqual(r.status_code, 403)
        self.assertTrue(seen.called)
        from voice.views import _token_ok
        from django.test import RequestFactory
        rf = RequestFactory()
        self.assertTrue(_token_ok(rf.post(f"/api/voice/dialplan/?token={OLD}")))
        self.assertTrue(_token_ok(rf.post("/api/voice/dialplan/", {"token": NEW})))
        self.assertFalse(_token_ok(rf.post("/api/voice/dialplan/?token=bad")))
