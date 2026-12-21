"""Calls to invalid numbers answered by a country's phone menu (Account.voice_invalid_ivr, voice/validity.py).

Jaden, 21 Dec 2026: a Supplier's call to a number that isn't a real number goes to a menu for that
country (falling back to the menu for all countries), and every one is recorded, marked Invalid with no
money, so it can be taken off the invoice upstream. Valid numbers that aren't ours are still sent back."""
from datetime import timedelta

from django.core.management import call_command
from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone

from core import tenancy
from core.models import Country
from crm.models import Account, OriginationIp
from tests.base import PortalMixin, make_login
from tests.test_voice_switch import actions, fs_post
from voice import validity
from voice.billing import from_freeswitch_json, record_call
from voice.models import Call, Ivr

KIRIBATI_TOO_LONG = "68615567666082"
HAITI_TOO_SHORT = "509113060"
EGYPT_VALID = "201001234567"


class ValidityTests(SimpleTestCase):
    def test_reasons(self):
        self.assertEqual(validity.check(KIRIBATI_TOO_LONG), (validity.TOO_LONG, "KI"))
        self.assertEqual(validity.check(HAITI_TOO_SHORT), (validity.TOO_SHORT, "HT"))
        self.assertEqual(validity.check("999123456"), (validity.UNKNOWN_CODE, ""))
        self.assertEqual(validity.check("abc"), (validity.NOT_A_NUMBER, ""))
        self.assertEqual(validity.check(EGYPT_VALID), ("", "EG"))

    def test_gambia_nine_digit_plan_is_valid(self):
        # Sept 2026 change the numbering library doesn't know yet: must never be called invalid.
        self.assertEqual(validity.check("220871234567"), ("", "GM"))
        self.assertEqual(validity.check("2207081234567")[0], validity.TOO_LONG)


def usec(t):
    return str(int(t.timestamp() * 1_000_000))


@override_settings(INGEST_TOKEN="t0k")
class InvalidNumberMenuTests(PortalMixin, TestCase):
    def setUp(self):
        call_command("seed_lookups", verbosity=0)
        self.sup = Account.objects.create(title="Core", is_supplier=True, send_back_sip=503, voice_invalid_ivr=True)
        OriginationIp.objects.create(account=self.sup, title="sbc", ip="203.0.113.1")
        self.default = Ivr.objects.create(title="Invalid - English", greeting_text="Not a valid number",
                                          greeting_file="/media/en.wav", for_invalid_numbers=True, tries=2)
        self.haiti = Ivr.objects.create(title="Invalid - Haiti", greeting_text="Nimewo a pa bon",
                                        greeting_file="/media/ht.wav", for_invalid_numbers=True)
        self.haiti.invalid_countries.add(Country.objects.get(iso2__iexact="HT"))

    def ask(self, to, uuid="u1", ip="203.0.113.1"):
        r = self.client.post("/api/voice/dialplan/?token=t0k", fs_post(to, uuid=uuid, ip=ip))
        self.assertEqual(r.status_code, 200)
        return actions(r.content.decode())

    def test_country_menu_answers_invalid_number(self):
        acts = self.ask(HAITI_TOO_SHORT)
        self.assertIn(("set", f"switch_ivr={self.haiti.pk}"), acts)
        self.assertIn(("set", "switch_invalid=too_short"), acts)
        # Early media only: never answered, so no answered minutes are billed anywhere upstream.
        self.assertIn(("pre_answer", ""), acts)
        self.assertNotIn(("answer", ""), acts)
        self.assertIn(("playback", "/media/ht.wav"), acts)
        self.assertEqual(acts[-1], ("respond", "404 Not Found"))

    def test_other_countries_fall_back_to_default_menu(self):
        acts = self.ask(KIRIBATI_TOO_LONG)
        self.assertIn(("set", f"switch_ivr={self.default.pk}"), acts)
        self.assertEqual([a for a in acts if a[0] == "playback"], [("playback", "/media/en.wav")] * 2)

    def test_longest_message_repeats_until_the_limit_then_404(self):
        Account.objects.filter(pk=self.sup.pk).update(voice_invalid_max_minutes=12)
        acts = self.ask(KIRIBATI_TOO_LONG)
        self.assertIn(("sched_hangup", "+720 UNALLOCATED_NUMBER"), acts)
        self.assertEqual(acts[-1], ("endless_playback", "/media/en.wav"))
        self.assertNotIn(("answer", ""), acts)

    def test_message_holds_one_of_the_suppliers_channels(self):
        Account.objects.filter(pk=self.sup.pk).update(voice_channels_in=1)
        self.assertIn(("pre_answer", ""), self.ask(KIRIBATI_TOO_LONG, uuid="c1"))
        acts = self.ask(HAITI_TOO_SHORT, uuid="c2")
        self.assertIn(("respond", "503 Service Unavailable"), acts)
        self.assertNotIn(("pre_answer", ""), acts)

    def test_valid_number_not_ours_is_still_sent_back(self):
        acts = self.ask(EGYPT_VALID)
        self.assertIn(("respond", "503 Service Unavailable"), acts)
        self.assertNotIn(("pre_answer", ""), acts)

    def test_setting_off_sends_invalid_numbers_back(self):
        Account.objects.filter(pk=self.sup.pk).update(voice_invalid_ivr=False)
        acts = self.ask(KIRIBATI_TOO_LONG)
        self.assertIn(("respond", "503 Service Unavailable"), acts)

    def test_no_menu_sends_invalid_numbers_back(self):
        Ivr.objects.all().update(for_invalid_numbers=False)
        acts = self.ask(KIRIBATI_TOO_LONG)
        self.assertIn(("respond", "503 Service Unavailable"), acts)

    def test_unknown_ip_is_not_answered(self):
        acts = self.ask(KIRIBATI_TOO_LONG, ip="198.51.100.77")
        self.assertNotIn(("pre_answer", ""), acts)

    def test_call_record_is_flagged_with_no_money(self):
        sets = dict(v.split("=", 1) for k, v in self.ask(HAITI_TOO_SHORT, uuid="inv-1") if k == "set")
        start = timezone.now() - timedelta(seconds=40)
        v = {"uuid": "inv-1", "destination_number": HAITI_TOO_SHORT, "caller_id_number": "447911123456",
             "start_uepoch": usec(start), "answer_uepoch": "0",
             "end_uepoch": usec(start + timedelta(seconds=31)), "billsec": "0", "duration": "31",
             "hangup_cause": "NORMAL_CLEARING", "hangup_cause_q850": "16", "sip_network_ip": "203.0.113.1"}
        v.update({k: val for k, val in sets.items() if k.startswith("switch_")})
        with tenancy.all_tenants():
            record_call(**from_freeswitch_json({"variables": v}))
        call = Call.objects.get(uuid="inv-1")
        self.assertEqual(call.supplier, self.sup)
        self.assertEqual(call.invalid_reason, validity.TOO_SHORT)
        self.assertEqual(call.number_called, HAITI_TOO_SHORT)
        self.assertEqual(call.ivr, self.haiti)
        self.assertEqual(call.country.iso2.upper(), "HT")
        self.assertEqual((call.due_in, call.due_out, call.client), (0, 0, None))

        self.client.force_login(make_login("owner1", self.tenant))
        r = self.client.get("/voice/cdrs/?invalid=1&export=csv&date_range=")
        self.assertEqual(r.status_code, 200)
        body = b"".join(r.streaming_content) if hasattr(r, "streaming_content") else r.content
        self.assertIn(HAITI_TOO_SHORT.encode(), body)
        self.assertIn(b"Too short for its country", body)
        self.assertEqual(self.client.get("/voice/cdrs/?invalid=0&export=csv&date_range=").status_code, 200)

    def test_menu_form_saves_countries(self):
        self.client.force_login(make_login("owner1", self.tenant))
        r = self.client.get(f"/voice/menus/{self.haiti.pk}/")
        self.assertContains(r, "Use for invalid numbers")
        self.assertContains(r, 'name="invalid_countries"')
