"""Calls to invalid numbers answered by a country's phone menu (Account.voice_invalid_ivr, voice/validity.py).

Jaden, 22 Dec 2026: Core makes its own test calls (billing reconciliation, route quality) only to invalid
numbers. With the Supplier's setting on they are answered, play "Please wait" in the dialled country's
language (or a menu picked for that country), are billed to the Supplier per second from their Calls rate
card, and are tagged Invalid. Valid numbers that aren't ours are still sent back."""
from datetime import timedelta
from decimal import Decimal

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

    def test_shared_country_codes_find_the_right_country(self):
        # +1 242 is the Bahamas, not the US, even when the number is too short (Codex review on #322).
        self.assertEqual(validity.check("1242555"), (validity.TOO_SHORT, "BS"))
        self.assertEqual(validity.check("17588888824")[1], "LC")
        self.assertEqual(validity.check("77012")[1], "KZ")
        # No country's leading digits match: the code's main country.
        self.assertEqual(validity.check("1212555")[1], "US")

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
        self.rate_card()

    def rate_card(self):
        """Core's Calls rate card (Money in): Haiti at 0.015 a minute; Kiribati and Azerbaijan priced too,
        because invalid numbers are only answered where there is Money in (#343)."""
        from inventory import ratecards as rc
        d = rc.draft_for(self.sup, rc.IN, channel=rc.VOICE)
        rc.set_line(d, Country.objects.get(iso2__iexact="HT"), None, Decimal("0.0150"))
        rc.set_line(d, Country.objects.get(iso2__iexact="KI"), None, Decimal("0.0200"))
        rc.set_line(d, Country.objects.get(iso2__iexact="AZ"), None, Decimal("0.0200"))
        rc.publish(d, timezone.now() - timedelta(days=1))

    def test_unknown_country_code_is_sent_back_not_answered_free(self):
        acts = self.ask("999123456")
        self.assertIn(("respond", "503 Service Unavailable"), acts)
        self.assertNotIn(("answer", ""), acts)

    def test_unpriced_shared_code_region_is_not_carried_on(self):
        # Astra's review on PR 346: with carry-on also on, an unpriced invalid number in a shared calling code
        # (+1 242 Bahamas, too short) must be sent back, not carried on because the parent region (US) is priced.
        from crm.models import TerminationIp
        from inventory import ratecards as rc
        us = Country.objects.get(iso2__iexact="US")
        d = rc.draft_for(self.sup, rc.IN, channel=rc.VOICE)
        rc.set_line(d, us, None, Decimal("0.0100"))
        rc.publish(d, timezone.now() - timedelta(minutes=1))
        cli = Account.objects.create(title="Any number", is_client=True, voice_termination=True, client_kind="route")
        d = rc.draft_for(cli, rc.OUT, channel=rc.VOICE)
        rc.set_line(d, us, None, Decimal("0.0010"))
        rc.publish(d, timezone.now() - timedelta(minutes=1))
        TerminationIp.objects.create(account=cli, title="main", ip="198.51.100.9")
        Account.objects.filter(pk=self.sup.pk).update(voice_onward=True)
        self.assertEqual(validity.check("1242555"), (validity.TOO_SHORT, "BS"))
        acts = self.ask("1242555", uuid="bs-unpriced")
        self.assertIn(("respond", "503 Service Unavailable"), acts)
        self.assertNotIn(("answer", ""), acts)
        self.assertFalse([a for a in acts if a[0] == "bridge" or "198.51.100.9" in a[1]], acts)

    def test_country_not_on_the_rate_card_is_sent_back(self):
        acts = self.ask("6919111", uuid="fm")   # Micronesia, too short: invalid but not on Core's card
        self.assertEqual(validity.check("6919111")[1], "FM")
        self.assertIn(("respond", "503 Service Unavailable"), acts)
        self.assertNotIn(("answer", ""), acts)

    def ask(self, to, uuid="u1", ip="203.0.113.1"):
        r = self.client.post("/api/voice/dialplan/?token=t0k", fs_post(to, uuid=uuid, ip=ip))
        self.assertEqual(r.status_code, 200)
        return actions(r.content.decode())

    def test_country_menu_answers_invalid_number(self):
        acts = self.ask(HAITI_TOO_SHORT)
        self.assertIn(("set", f"switch_ivr={self.haiti.pk}"), acts)
        self.assertIn(("set", "switch_invalid=too_short"), acts)
        self.assertIn(("answer", ""), acts)
        self.assertIn(("sched_hangup", "+14400 ALLOTTED_TIMEOUT"), acts)
        self.assertEqual(acts[-1], ("endless_playback", "/media/ht.wav"))

    def test_other_countries_fall_back_to_default_menu(self):
        acts = self.ask(KIRIBATI_TOO_LONG)
        self.assertIn(("set", f"switch_ivr={self.default.pk}"), acts)
        self.assertEqual(acts[-1], ("endless_playback", "/media/en.wav"))

    def test_shared_code_uses_that_countrys_menu_and_rate(self):
        from inventory import ratecards as rc
        bahamas, us = Country.objects.get(iso2__iexact="BS"), Country.objects.get(iso2__iexact="US")
        bs_menu = Ivr.objects.create(title="Invalid - Bahamas", greeting_text="Bahamas", greeting_file="/media/bs.wav",
                                     for_invalid_numbers=True)
        bs_menu.invalid_countries.add(bahamas)
        us_menu = Ivr.objects.create(title="Invalid - US", greeting_text="US", greeting_file="/media/us.wav",
                                     for_invalid_numbers=True)
        us_menu.invalid_countries.add(us)
        d = rc.draft_for(self.sup, rc.IN, channel=rc.VOICE)
        rc.set_line(d, bahamas, None, Decimal("0.0400"))
        rc.set_line(d, us, None, Decimal("0.0010"))
        rc.publish(d, timezone.now() - timedelta(hours=1))
        sets = dict(v.split("=", 1) for k, v in self.ask("1242555", uuid="bs-1") if k == "set")
        self.assertEqual(sets["switch_ivr"], str(bs_menu.pk))
        start = timezone.now() - timedelta(seconds=70)
        v = {"uuid": "bs-1", "destination_number": "1242555", "start_uepoch": usec(start),
             "answer_uepoch": usec(start), "end_uepoch": usec(start + timedelta(seconds=60)), "billsec": "60",
             "duration": "60", "hangup_cause": "NORMAL_CLEARING", "sip_network_ip": "203.0.113.1"}
        v.update({k: val for k, val in sets.items() if k.startswith("switch_")})
        with tenancy.all_tenants():
            record_call(**from_freeswitch_json({"variables": v}))
        call = Call.objects.get(uuid="bs-1")
        self.assertEqual((call.country, call.rate_in, call.due_in), (bahamas, Decimal("0.0400"), Decimal("0.04000")))

    def test_longest_call_is_the_suppliers_limit(self):
        Account.objects.filter(pk=self.sup.pk).update(voice_invalid_max_seconds=748)
        acts = self.ask(KIRIBATI_TOO_LONG)
        self.assertIn(("sched_hangup", "+748 ALLOTTED_TIMEOUT"), acts)
        self.assertEqual(acts[-1], ("endless_playback", "/media/en.wav"))

    def test_message_holds_one_of_the_suppliers_channels(self):
        Account.objects.filter(pk=self.sup.pk).update(voice_channels_in=1)
        self.assertIn(("answer", ""), self.ask(KIRIBATI_TOO_LONG, uuid="c1"))
        acts = self.ask(HAITI_TOO_SHORT, uuid="c2")
        self.assertIn(("respond", "503 Service Unavailable"), acts)
        self.assertNotIn(("answer", ""), acts)

    def test_valid_number_not_ours_is_still_sent_back(self):
        acts = self.ask(EGYPT_VALID)
        self.assertIn(("respond", "503 Service Unavailable"), acts)
        self.assertNotIn(("answer", ""), acts)

    def test_setting_off_sends_invalid_numbers_back(self):
        Account.objects.filter(pk=self.sup.pk).update(voice_invalid_ivr=False)
        acts = self.ask(KIRIBATI_TOO_LONG)
        self.assertIn(("respond", "503 Service Unavailable"), acts)

    def test_library_menu_in_the_countrys_language(self):
        # No menu picked for invalid numbers: the portal's ready-made "Please wait" in the country's language.
        Ivr.objects.all().update(for_invalid_numbers=False)

        def menu_key(to, uuid):
            pk = int(dict(a[1].split("=", 1) for a in self.ask(to, uuid=uuid) if a[0] == "set")["switch_ivr"])
            return Ivr.objects.get(pk=pk).library_key
        self.assertEqual(menu_key(HAITI_TOO_SHORT, "l1"), "wait-fr")
        self.assertEqual(menu_key("994551184", "l2"), "wait-az")   # Azerbaijan, too short
        self.assertEqual(menu_key(KIRIBATI_TOO_LONG, "l3"), "wait-en")
        # A language the portal doesn't have (deleted, or audio not made yet) falls back to English.
        Ivr.objects.filter(library_key="wait-fr").delete()
        self.assertEqual(menu_key(HAITI_TOO_SHORT, "l4"), "wait-en")

    def test_no_menu_at_all_sends_invalid_numbers_back(self):
        from voice import library
        from voice.models import IvrLibraryAdded
        for key, *_r in library.PLEASE_WAIT:
            IvrLibraryAdded.objects.get_or_create(key=key)  # deleted library menus stay deleted
        Ivr.objects.all().delete()
        acts = self.ask(KIRIBATI_TOO_LONG)
        self.assertIn(("respond", "503 Service Unavailable"), acts)

    def test_unknown_ip_is_not_answered(self):
        acts = self.ask(KIRIBATI_TOO_LONG, ip="198.51.100.77")
        self.assertNotIn(("answer", ""), acts)

    def test_call_record_is_flagged_and_billed_to_the_supplier(self):
        sets = dict(v.split("=", 1) for k, v in self.ask(HAITI_TOO_SHORT, uuid="inv-1") if k == "set")
        start = timezone.now() - timedelta(seconds=40)
        v = {"uuid": "inv-1", "destination_number": HAITI_TOO_SHORT, "caller_id_number": "447911123456",
             "start_uepoch": usec(start), "answer_uepoch": usec(start + timedelta(seconds=1)),
             "end_uepoch": usec(start + timedelta(seconds=31)), "billsec": "30", "duration": "31",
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
        self.assertEqual((call.billable_seconds, call.rate_in, call.due_out, call.client), (30, Decimal("0.0150"), 0, None))
        self.assertEqual(call.due_in, Decimal("0.00750"))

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
