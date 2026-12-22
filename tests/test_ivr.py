"""Voice brought level with SMS, and our own phone menus (IVRs).

* Collect / terminate / send back: a supplier's full-stream call to a number that isn't ours is refused with
  their send-back code (e.g. 503) and, if they keep records, listed in Call records.
* Voice rate cards (per minute) price calls whose billing group has no voice rate.
* A range's Max duration hangs the call up.
* Phone menus: the switch's steps (answer, menu, key), billing (Money out only for the Client's part),
  voicemail, and the portal pages.
The real SIP calls are made by the "Voice switch makes a real test call" job (scripts/voice-test-call.sh)."""
import shutil
import tempfile
import xml.etree.ElementTree as ET
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from unittest import mock

from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone

from core import tenancy
from core.models import Country, Currency, PaymentTerms
from crm.models import Account, OriginationIp, TerminationIp
from inventory import ratecards as rc
from inventory import services
from inventory.models import BillingGroup, BillingGroupRate, Number
from tests.base import PortalMixin, make_login, make_portal
from voice.billing import from_freeswitch_json, record_call
from voice.models import Call, Ivr, IvrOption, Voicemail


def fs_post(to, uuid="u1", caller="447700900123", ip="203.0.113.1", context="public"):
    return {"section": "dialplan", "Unique-ID": uuid, "Hunt-Context": context, "Hunt-Destination-Number": to,
            "Hunt-Caller-ID-Number": caller, "Hunt-Network-Addr": ip}


def actions(xml):
    return [(a.get("application"), a.get("data")) for a in ET.fromstring(xml).iter("action")]


def usec(dt):
    return str(int(dt.timestamp() * 1_000_000))


def fake_flite(cmd, **kw):
    Path(cmd[cmd.index("-o") + 1]).write_bytes(b"RIFF\x24\x00\x00\x00WAVEfmt " + b"\x00" * 100)


class Base(PortalMixin, TestCase):
    def setUp(self):
        self.media = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.media, True)
        o = override_settings(INGEST_TOKEN="t0k", VOICE_MEDIA_DIR=self.media)
        o.enable()
        self.addCleanup(o.disable)
        # No ready-made IVR audio unless a test adds some (LibraryTests), so counts here stay exact.
        self.library_audio = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.library_audio, True)
        p = mock.patch("voice.library_setup.AUDIO_DIR", self.library_audio)
        p.start()
        self.addCleanup(p.stop)
        call_command("seed_lookups", verbosity=0)
        self.terms = PaymentTerms.objects.get(title="30/45")
        self.uk = Country.objects.get(name="United Kingdom")
        self.sup = Account.objects.create(title="Sup", is_supplier=True)
        self.cli = Account.objects.create(title="Cli", is_client=True)
        self.other = Account.objects.create(title="Other client", is_client=True)
        self.g = BillingGroup.objects.create(supplier=self.sup, title="Voice", routing_type="voice", country=self.uk,
                                             currency=Currency.objects.get(code="GBP"))
        BillingGroupRate.objects.create(billing_group=self.g, channel="voice", slot=1, payment_terms=self.terms,
                                        rate_in=Decimal("0.06"), rate_out=Decimal("0.04"))
        services.add_numbers(self.g, ["442079460000", "442079460001"])
        self.num = Number.objects.get(number="442079460000")
        services.allocate(Number.objects.filter(pk=self.num.pk), self.cli, self.terms)
        TerminationIp.objects.create(account=self.cli, title="main", ip="198.51.100.1")
        TerminationIp.objects.create(account=self.other, title="main", ip="198.51.100.9")
        OriginationIp.objects.create(account=self.sup, title="sbc", ip="203.0.113.1")

    def ask(self, data):
        return self.client.post("/api/voice/dialplan/?token=t0k", data)

    def menu(self, **kw):
        kw.setdefault("title", "Main")
        kw.setdefault("greeting_text", "Press 1 for sales")
        kw.setdefault("greeting_file", str(Path(self.media) / "g.wav"))
        return Ivr.objects.create(**kw)

    def cdr(self, uuid, to, billsec, **v):
        start = timezone.now() - timedelta(seconds=billsec + 2)
        answer = start + timedelta(seconds=1)
        end = answer + timedelta(seconds=billsec)
        base = {"uuid": uuid, "destination_number": to, "caller_id_number": "447700900123",
                "start_uepoch": usec(start), "answer_uepoch": usec(answer) if billsec else "0",
                "end_uepoch": usec(end), "billsec": str(billsec), "duration": str(billsec + 1),
                "hangup_cause": "NORMAL_CLEARING", "hangup_cause_q850": "16", "sip_network_ip": "203.0.113.1"}
        base.update(v)
        with tenancy.all_tenants():
            return record_call(**from_freeswitch_json({"variables": base}))


class SendBackTests(Base):
    def test_full_stream_call_not_ours_gets_suppliers_503_and_is_kept(self):
        self.sup.send_back_sip = 503
        self.sup.save()
        acts = actions(self.ask(fs_post("442079999999")).content)
        self.assertIn(("respond", "503 Service Unavailable"), acts)
        c = self.cdr("sb1", "442079999999", 0, switch_sip_code="503")
        self.assertEqual((c.pk is not None, c.sip_code, c.supplier, c.client, c.due_in), (True, 503, self.sup, None, 0))
        self.assertEqual(c.tenant_id, self.tenant.pk)

    def test_not_kept_when_supplier_turned_records_off(self):
        self.sup.record_sent_back = False
        self.sup.save()
        c = self.cdr("sb2", "442079999999", 0, switch_sip_code="404")
        self.assertIsNone(c.pk)
        c = self.cdr("sb3", "442079999998", 0, switch_sip_code="404", sip_network_ip="192.0.2.77")  # unknown IP
        self.assertIsNone(c.pk)


class VoiceRateCardTests(Base):
    def test_card_prices_calls_when_group_has_no_voice_rate(self):
        self.g.rates.all().delete()
        from inventory.models import AllocationRate
        AllocationRate.objects.all().delete()  # an allocation's own rate is more exact and would win
        rc.add_full_stream(self.sup, self.uk, Decimal("0.02"), timezone.now() - timedelta(days=1), channel=rc.VOICE)
        out = rc.draft_for(self.cli, rc.OUT, channel=rc.VOICE)
        rc.set_line(out, self.uk, None, Decimal("0.015"))
        rc.publish(out, timezone.now() - timedelta(days=1))
        # an SMS card doesn't price calls
        sms = rc.draft_for(self.sup, rc.IN)
        rc.set_line(sms, self.uk, None, Decimal("0.9"))
        rc.publish(sms, timezone.now() - timedelta(days=1))
        c = self.cdr("rc1", "442079460000", 60)
        self.assertEqual((c.rate_in, c.rate_out), (Decimal("0.02"), Decimal("0.015")))
        self.assertEqual((c.due_in, c.due_out), (Decimal("0.02000"), Decimal("0.01500")))

    def test_rate_card_page_has_a_calls_card(self):
        self.client.force_login(make_login("owner1", self.tenant))
        r = self.client.post(f"/accounts/{self.sup.pk}/rate-card/", {
            "side": "in", "ch": "voice", "action": "full_stream", "country": self.uk.pk, "rate": "0.012",
            "effective_from": ""})
        self.assertRedirects(r, f"/accounts/{self.sup.pk}/rate-card/?side=in&ch=voice", fetch_redirect_response=False)
        self.assertEqual(rc.in_use(self.sup, rc.IN, channel=rc.VOICE).lines.get().rate, Decimal("0.012"))
        self.assertIsNone(rc.in_use(self.sup, rc.IN))  # the SMS card is untouched
        page = self.client.get(f"/accounts/{self.sup.pk}/rate-card/?side=in&ch=voice").content.decode()
        self.assertIn("per minute", page)
        r = self.client.get(f"/accounts/{self.sup.pk}/rate-card/{rc.in_use(self.sup, rc.IN, channel=rc.VOICE).pk}.xlsx")
        self.assertIn("Voice rate card", r["Content-Disposition"])


class MaxDurationTests(Base):
    @override_settings(VOICE_MAX_CALL_HOURS=1)
    def test_range_cannot_extend_platform_limit(self):
        self.g.max_duration = 7200
        self.g.save()
        acts = actions(self.ask(fs_post("442079460000")).content)
        self.assertIn(("set", "execute_on_answer=sched_hangup +3600 ALLOTTED_TIMEOUT"), acts)

    def test_range_max_duration_hangs_up(self):
        self.g.max_duration = 3600
        self.g.save()
        acts = actions(self.ask(fs_post("442079460000")).content)
        self.assertIn(("set", "execute_on_answer=sched_hangup +3600 ALLOTTED_TIMEOUT"), acts)


class IvrSwitchTests(Base):
    def setUp(self):
        super().setUp()
        self.m = self.menu()
        IvrOption.objects.create(ivr=self.m, key="1", action=IvrOption.CLIENT)
        IvrOption.objects.create(ivr=self.m, key="2", action=IvrOption.OTHER_CLIENT, target_client=self.other)
        IvrOption.objects.create(ivr=self.m, key="*", action=IvrOption.SIP, target_address="203.0.113.50:5080",
                                 target_number="")
        IvrOption.objects.create(ivr=self.m, key="9", action=IvrOption.VOICEMAIL, max_seconds=60,
                                 message_file=str(Path(self.media) / "vm.wav"))
        IvrOption.objects.create(ivr=self.m, key="none", action=IvrOption.HANGUP)
        self.num.ivr = self.m
        self.num.save()

    @override_settings(VOICE_MAX_CALL_HOURS=0.5)
    def test_menu_arms_timer_before_transfer_without_restarting_on_client(self):
        acts = actions(self.ask(fs_post("442079460000")).content)
        timer = ("sched_hangup", "+1800 ALLOTTED_TIMEOUT")
        self.assertLess(acts.index(("answer", "")), acts.index(timer))
        self.assertLess(acts.index(timer), acts.index(("transfer", f"menu_{self.m.pk}_{self.num.pk} XML ivr")))
        client = self.key("1")
        self.assertIn("bridge", dict(client))
        self.assertFalse(any("sched_hangup" in app or "sched_hangup" in arg for app, arg in client))

    def test_number_with_menu_is_answered_then_menu_plays(self):
        acts = actions(self.ask(fs_post("442079460000")).content)
        self.assertIn(("answer", ""), acts)
        self.assertIn(("transfer", f"menu_{self.m.pk}_{self.num.pk} XML ivr"), acts)
        self.assertIn(("set", f"switch_ivr={self.m.pk}"), acts)
        self.assertLess(acts.index(("set", "switch_raw_number=${destination_number}")),
                        acts.index(("transfer", f"menu_{self.m.pk}_{self.num.pk} XML ivr")))
        acts = dict(actions(self.ask(fs_post(f"menu_{self.m.pk}_{self.num.pk}", context="ivr")).content))
        self.assertTrue(acts["play_and_get_digits"].startswith(f"1 1 3 5000 none {self.media}/g.wav "))
        self.assertIn(r" ^[\*129]$ ", acts["play_and_get_digits"])
        self.assertEqual(acts["transfer"], f"ivr_{self.m.pk}_{self.num.pk}_${{ivr_digit}} XML ivr")

    def test_menu_works_without_a_client_on_the_number(self):
        other = Number.objects.get(number="442079460001")  # not allocated
        other.ivr = self.m
        other.save()
        acts = actions(self.ask(fs_post("442079460001")).content)
        self.assertIn(("answer", ""), acts)

    def key(self, k, number=None):
        n = number or self.num
        return actions(self.ask(fs_post(f"ivr_{self.m.pk}_{n.pk}_{k}", context="ivr")).content)

    def test_each_key(self):
        a = dict(self.key("1"))
        self.assertEqual(a["bridge"], "sofia/external/442079460000@198.51.100.1")
        self.assertIn(("set", f"switch_ivr_client={self.cli.pk}"), self.key("1"))
        a = dict(self.key("2"))
        self.assertEqual(a["bridge"], "sofia/external/442079460000@198.51.100.9")
        self.assertEqual(dict(self.key("*"))["bridge"], "sofia/external/442079460000@203.0.113.50:5080")
        vm = dict(self.key("9"))
        self.assertEqual(vm["record"], f"{self.media}/voicemail/${{uuid}}.wav 60 200 4")
        self.assertIn(("hangup", "NORMAL_CLEARING"), self.key(""))  # no key -> its choice: hang up
        self.assertIn(("hangup", "NORMAL_CLEARING"), self.key("5"))  # not a choice

    def test_another_portals_menu_or_number_never_used(self):
        t2 = make_portal("Other portal")
        with tenancy.use_tenant(t2):
            foreign = Ivr.objects.create(title="Theirs", greeting_text="x")
        acts = actions(self.ask(fs_post(f"menu_{foreign.pk}_{self.num.pk}", context="ivr")).content)
        self.assertEqual(acts, [("hangup", "NORMAL_CLEARING")])
        self.assertIn(b'status="not found"', self.ask(fs_post("menu_x;rm", context="ivr")).content)

    def test_menu_transfer_keeps_raw_supplier_number(self):
        call = self.cdr("raw-menu", f"ivr_{self.m.pk}_{self.num.pk}_1", 20,
                        switch_ivr=str(self.m.pk), switch_ivr_key="1",
                        switch_raw_number="1234#02079460000", switch_route_number="442079460000")
        self.assertEqual(call.raw_number_called, "1234#02079460000")
        self.assertEqual(call.number_called, "442079460000")

    def test_billing_client_paid_only_for_their_part(self):
        start = timezone.now() - timedelta(seconds=70)
        bridged = start + timedelta(seconds=10)
        end = start + timedelta(seconds=70)
        c = self.cdr("iv1", f"ivr_{self.m.pk}_{self.num.pk}_1", 60, switch_ivr=str(self.m.pk), switch_ivr_key="1",
                     switch_route_number="442079460000",
                     switch_ivr_client=str(self.cli.pk), start_uepoch=usec(start),
                     answer_uepoch=usec(start), bridge_uepoch=usec(bridged), end_uepoch=usec(end))
        self.assertEqual((c.ivr, c.ivr_key, c.client, c.client_seconds), (self.m, "1", self.cli, 60))
        self.assertEqual(c.due_in, Decimal("0.06000"))  # 60s from the Supplier
        c = self.cdr("iv2", "442079460000", 60, switch_ivr=str(self.m.pk), switch_ivr_key="2",
                     switch_ivr_client=str(self.other.pk), bridge_uepoch=usec(timezone.now() - timedelta(seconds=31)),
                     end_uepoch=usec(timezone.now() - timedelta(seconds=1)))
        self.assertEqual((c.client, c.client_seconds), (self.other, 30))
        self.assertEqual(c.due_out, Decimal("0.02000"))  # 30s at the group's 0.04
        c = self.cdr("iv3", "442079460000", 20, switch_ivr=str(self.m.pk), switch_ivr_key="none")
        self.assertEqual((c.client, c.client_seconds, c.due_out), (None, 0, 0))
        self.assertEqual(c.due_in, Decimal("0.02000"))

    def test_voicemail_is_listed(self):
        folder = Path(self.media) / "voicemail"
        folder.mkdir()
        (folder / "vm1.wav").write_bytes(b"RIFF" + b"\x00" * 4000)
        self.cdr("vm1", "442079460000", 12, switch_ivr=str(self.m.pk), switch_ivr_key="9",
                 switch_voicemail=str(folder / "vm1.wav"))
        vm = Voicemail.objects.get()
        self.assertEqual((vm.call_uuid, vm.number, vm.ivr, vm.caller_id), ("vm1", self.num, self.m, "447700900123"))
        # a path that isn't the call's own file in our folder is ignored
        self.cdr("vm2", "442079460000", 12, switch_ivr=str(self.m.pk), switch_voicemail="/etc/passwd")
        self.assertEqual(Voicemail.objects.count(), 1)


@override_settings(VOICE_UPLOAD_MAX_MB=1)
class IvrPageTests(Base):
    def setUp(self):
        super().setUp()
        self.client.force_login(make_login("owner1", self.tenant))

    def post(self, url="/voice/menus/new/", **extra):
        data = {"title": "Main", "greeting_source": "text", "greeting_text": "Press 1 for sales.",
                "voice": "slt", "wait_seconds": "5", "tries": "3", "invalid_text": "Sorry.",
                "act_1": "client", "label_1": "Sales", "act_9": "voicemail", "msg_9": "Leave a message.",
                "max_9": "90", "act_none": "hangup", "numbers": [str(self.num.pk)]}
        data.update(extra)
        with mock.patch("voice.ivr.shutil.which", return_value="/usr/bin/flite"), \
                mock.patch("voice.ivr.subprocess.run", side_effect=fake_flite):
            return self.client.post(url, data)

    def test_make_a_menu_and_put_it_on_a_number(self):
        r = self.post()
        m = Ivr.objects.get()
        self.assertRedirects(r, f"/voice/menus/{m.pk}/", fetch_redirect_response=False)
        self.assertTrue(Path(m.greeting_file).exists() and m.greeting_file.startswith(self.media))
        self.assertTrue(m.invalid_file)
        self.assertEqual(sorted(m.options.values_list("key", "action")),
                         [("1", "client"), ("9", "voicemail"), ("none", "hangup")])
        self.assertTrue(m.options.get(key="9").message_file)
        self.num.refresh_from_db()
        self.assertEqual(self.num.ivr, m)
        self.assertEqual(self.client.get(f"/voice/menus/{m.pk}/audio/greeting/").status_code, 200)
        self.assertContains(self.client.get("/voice/menus/"), "Main")
        self.assertContains(self.client.get(f"/voice/menus/{m.pk}/"), "Press 1 for sales.")
        # taking the number off and deleting the menu
        self.post(f"/voice/menus/{m.pk}/", numbers=[])
        self.num.refresh_from_db()
        self.assertIsNone(self.num.ivr)
        self.client.post(f"/voice/menus/{m.pk}/", {"action": "delete"})
        self.assertFalse(Ivr.objects.exists())

    def test_problems_are_explained(self):
        r = self.post(act_1="sip", addr_1="sip:bad address", act_9="", act_none="")
        self.assertContains(r, "type the SIP address")
        r = self.post(act_1="", act_9="", act_none="")
        self.assertContains(r, "Give at least one key (or No key pressed) something to do")
        self.assertFalse(Ivr.objects.exists())

    def test_upload_only_wav_or_mp3(self):
        bad = SimpleUploadedFile("x.wav", b"<?php nope ?>" * 10)
        r = self.post(greeting_source="upload", greeting_upload=bad)
        self.assertContains(r, "a WAV or MP3 file. Save the recording")
        good = SimpleUploadedFile("hello.mp3", b"ID3\x03\x00" + b"\x00" * 200)
        self.post(greeting_source="upload", greeting_upload=good)
        self.assertTrue(Ivr.objects.get().greeting_file.endswith(".mp3"))

    def test_other_portal_cant_open_it(self):
        self.post()
        m = Ivr.objects.get()
        t2 = make_portal("Other")
        self.client.force_login(make_login("owner2", t2))
        with tenancy.use_tenant(t2):
            self.assertEqual(self.client.get(f"/voice/menus/{m.pk}/").status_code, 404)
            self.assertEqual(self.client.get(f"/voice/menus/{m.pk}/audio/greeting/").status_code, 404)

    def test_voicemail_page(self):
        f = Path(self.media) / "voicemail" / "abc.wav"
        f.parent.mkdir()
        f.write_bytes(b"RIFF" + b"\x00" * 100)
        vm = Voicemail.objects.create(call_uuid="abc", number=self.num, caller_id="447700900123", seconds=5,
                                      file=str(f), created_at=timezone.now())
        self.assertContains(self.client.get("/voice/voicemail/"), "447700900123")
        self.assertEqual(self.client.get(f"/voice/voicemail/{vm.pk}.wav").status_code, 200)
        self.client.post("/voice/voicemail/", {"vm": vm.pk, "action": "heard"})
        vm.refresh_from_db()
        self.assertTrue(vm.heard)
        self.client.post("/voice/voicemail/", {"vm": vm.pk, "action": "delete"})
        self.assertFalse(Voicemail.objects.exists() or f.exists())


class IvrLastsUntilHangUpTests(Base):
    """Jaden (22 Dec 2026): an IVR lasts until the caller disconnects. No one-hour menu cap any more; only
    the timer every call has (range Max duration, else the platform ceiling for lost hang-ups)."""

    @override_settings(VOICE_MAX_CALL_HOURS=4)
    def test_no_one_hour_menu_cap(self):
        m = self.menu()
        IvrOption.objects.create(ivr=m, key="none", action=IvrOption.REPEAT)
        self.num.ivr = m
        self.num.save()
        acts = actions(self.ask(fs_post("442079460000")).content)
        self.assertIn(("sched_hangup", "+14400 ALLOTTED_TIMEOUT"), acts)
        self.assertNotIn(("sched_hangup", "+3600 ALLOTTED_TIMEOUT"), acts)
        # a silent caller isn't cut off either
        self.assertFalse(any(arg.startswith("media_timeout") for app, arg in acts if app == "set"))


class LibraryTests(Base):
    """Every portal gets the ready-made IVRs (voice/library.py), and numbers get "Please wait" by default."""

    def setUp(self):
        super().setUp()
        from voice import library
        for key, *_ in library.clips():
            (self.library_audio / f"{key}.mp3").write_bytes(b"ID3\x03\x00" + b"\x00" * 3000)
        self.client.force_login(make_login("owner1", self.tenant))

    def test_every_portal_gets_every_library_ivr_once(self):
        from voice import library
        r = self.client.get("/voice/menus/")
        self.assertContains(r, "Please wait (default)")
        self.assertContains(r, "Please wait - Arabic")
        self.assertContains(r, "Main menu (example)")
        n = len(library.PLEASE_WAIT) + len(library.EXAMPLES)
        self.assertEqual(Ivr.objects.count(), n)
        self.client.get("/voice/menus/")
        self.assertEqual(Ivr.objects.count(), n)
        # each has its own copy of the audio, playable in the browser
        m = Ivr.objects.get(library_key="wait-pt")
        self.assertTrue(m.greeting_file.startswith(self.media) and Path(m.greeting_file).exists())
        self.assertEqual(self.client.get(f"/voice/menus/{m.pk}/audio/greeting/").status_code, 200)
        # a deleted one stays deleted
        self.client.post(f"/voice/menus/{m.pk}/", {"action": "delete"})
        self.client.get("/voice/menus/")
        self.assertFalse(Ivr.objects.filter(library_key="wait-pt").exists())
        # another portal gets its own full set, and never sees this one's
        t2 = make_portal("Other")
        self.client.force_login(make_login("owner2", t2))
        with tenancy.use_tenant(t2):
            self.client.get("/voice/menus/")
            self.assertEqual(Ivr.objects.count(), n)
            mine = Ivr.unscoped.filter(tenant=self.tenant).first().pk
            self.assertEqual(self.client.get(f"/voice/menus/{mine}/").status_code, 404)

    def test_please_wait_repeats_until_hang_up(self):
        from voice.library_setup import default_menu
        m = default_menu()
        self.assertEqual(m.title, "Please wait (default)")
        self.assertEqual(list(m.options.values_list("key", "action")), [("none", "repeat")])
        self.assertEqual(m.wait_seconds, 5)  # said again after 5 seconds of quiet (Jaden)
        acts = actions(self.ask(fs_post(f"menu_{m.pk}_{self.num.pk}", context="ivr")).content)
        self.assertIn("play_and_get_digits", [a for a, _ in acts])
        acts = actions(self.ask(fs_post(f"ivr_{m.pk}_{self.num.pk}_", context="ivr")).content)
        self.assertIn(("transfer", f"menu_{m.pk}_{self.num.pk} XML ivr"), acts)

    def test_allocating_offers_ivrs_and_defaults_to_please_wait(self):
        n2 = Number.objects.get(number="442079460001")
        r = self.client.post("/numbers/bulk/", {"action": "allocate", "ids": [n2.pk]})
        self.assertContains(r, "IVR (for calls)")
        self.assertContains(r, "Please wait - Arabic")
        default = Ivr.objects.get(library_key="wait-en")
        self.assertContains(r, f'<option value="{default.pk}" selected>')
        r = self.client.post("/numbers/bulk/", {"action": "allocate", "ids": [n2.pk], "confirm": "1",
                                                "client": self.cli.pk, "use_for": "voice", "ivr": default.pk})
        self.assertEqual(r.status_code, 302)
        n2.refresh_from_db()
        self.assertEqual(n2.ivr, default)
        # "No IVR" sends calls straight to the Client
        self.client.post("/numbers/bulk/", {"action": "allocate", "ids": [n2.pk], "confirm": "1",
                                            "client": self.cli.pk, "use_for": "voice", "ivr": ""})
        n2.refresh_from_db()
        self.assertIsNone(n2.ivr)

    def test_blocked_number_in_a_mixed_selection_keeps_its_ivr(self):
        self.client.get("/voice/menus/")
        default = Ivr.objects.get(library_key="wait-en")
        arabic = Ivr.objects.get(library_key="wait-ar")
        free = Number.objects.get(number="442079460001")
        services.add_numbers(self.g, ["442079460002"])
        blocked = Number.objects.get(number="442079460002")
        blocked.ivr, blocked.blocked = arabic, True
        blocked.save()
        self.client.post("/numbers/bulk/", {"action": "allocate", "ids": [free.pk, blocked.pk], "confirm": "1",
                                            "client": self.cli.pk, "use_for": "voice", "ivr": default.pk})
        free.refresh_from_db()
        blocked.refresh_from_db()
        self.assertEqual(free.ivr, default)
        self.assertEqual(blocked.ivr, arabic)  # not allocated, so not changed
        self.assertFalse(blocked.allocations.filter(ends_at__isnull=True).exists())

    def test_sms_only_allocation_leaves_ivr_alone(self):
        sms = BillingGroup.objects.create(supplier=self.sup, title="SMS", routing_type="sms", country=self.uk,
                                          currency=Currency.objects.get(code="GBP"))
        services.add_numbers(sms, ["447700900555"])
        n = Number.objects.get(number="447700900555")
        self.client.get("/voice/menus/")
        default = Ivr.objects.get(library_key="wait-en")
        self.client.post("/numbers/bulk/", {"action": "allocate", "ids": [n.pk], "confirm": "1",
                                            "client": self.cli.pk, "use_for": "both", "ivr": default.pk})
        n.refresh_from_db()
        self.assertIsNone(n.ivr)

    def test_adding_dids_puts_the_chosen_ivr_on_them(self):
        r = self.client.get("/numbers/add/")
        self.assertContains(r, "IVR (for calls)")
        arabic = Ivr.objects.get(library_key="wait-ar")
        self.client.post("/numbers/add/", {"billing_group": self.g.pk, "mode": "list",
                                           "numbers": "442079460500\n442079460501", "ivr": arabic.pk})
        self.assertEqual(set(Number.objects.filter(number__startswith="44207946050")
                             .values_list("ivr", flat=True)), {arabic.pk})

    def test_set_ivr_on_selected_numbers(self):
        self.client.get("/voice/menus/")
        tamil = Ivr.objects.get(library_key="wait-ta")
        r = self.client.post("/numbers/bulk/", {"action": "ivr", "ids": [self.num.pk]})
        self.assertContains(r, "Set the IVR for 1 number")
        self.client.post("/numbers/bulk/", {"action": "ivr", "ids": [self.num.pk], "confirm": "1",
                                            "ivr": tamil.pk})
        self.num.refresh_from_db()
        self.assertEqual(self.num.ivr, tamil)


class NaturalVoiceTests(Base):
    def test_typed_words_use_the_natural_voice(self):
        from voice import ivr

        class FakeCommunicate:
            def __init__(self, text, voice, rate=None):
                self.voice = voice

            async def save(self, path):
                Path(path).write_bytes(b"ID3" + b"\x00" * 5000)

        with mock.patch("edge_tts.Communicate", FakeCommunicate):
            path = ivr.speak("Please wait", "en-GB-SoniaNeural", self.tenant.pk)
        self.assertTrue(path.endswith(".mp3") and Path(path).exists())

    def test_service_down_is_explained_not_robotic(self):
        from voice import ivr

        class Broken:
            def __init__(self, *a, **k):
                pass

            async def save(self, path):
                raise OSError("no internet")

        with mock.patch("edge_tts.Communicate", Broken), self.assertRaisesMessage(
                ivr.AudioProblem, "Couldn't reach the natural voice service"):
            ivr.speak("Please wait", "en-GB-SoniaNeural", self.tenant.pk)


class FirewallRulesTests(Base):
    def test_sip_only_from_listed_carriers(self):
        from io import StringIO
        TerminationIp.objects.create(account=self.cli, title="pbx", ip="pbx.example.com:5080", priority=3)
        out = StringIO()
        call_command("voice_firewall", stdout=out)
        text = out.getvalue()
        self.assertIn("ufw allow proto udp from 203.0.113.1 to any port 5060 comment 'SIP Sup (Supplier)'", text)
        self.assertIn("ufw allow proto udp from 198.51.100.1 to any port 5060", text)
        self.assertIn("ufw allow proto udp to any port 16384:32767", text)
        self.assertIn("Not added (a host name", text)
        out = StringIO()
        call_command("voice_firewall", "--rtp-listed-only", stdout=out)
        self.assertIn("ufw allow proto udp from 203.0.113.1 to any port 16384:32767", out.getvalue())
        self.assertNotIn("ufw allow proto udp to any port", out.getvalue())
