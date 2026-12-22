"""Set up, and afterwards check, a real test call through this copy's voice switch.
Used by scripts/voice-test-call.sh on a test or local copy, and by the automatic checks on GitHub.

The pretend carrier and client live in their own portal ("Voice switch test") with two numbers from
Ofcom's drama range (+44 20 7946 0xxx, never given to real phones):
  442079460990  allocated to the pretend client, whose termination IP is the switch's pretend
                client on 127.0.0.1 (it answers, talks for 3 seconds and hangs up)
  442079460991  not allocated, so the switch must refuse it with SIP 404
  442079460992  has a phone menu (IVR): key 1 sends the call to the pretend client, key 9 takes a voicemail
  442079469999  not ours at all: the pretend carrier (origination IP 127.0.0.1, send-back code 503) gets 503
  33699980000   not ours, in France: the pretend carrier's calls to France are carried on (calls to any
                number). The cheapest Client is dead (127.0.0.1:5999), so the switch must fail over to
                the pretend client, which answers; billed from the France Calls rate cards.
"""
from datetime import timedelta
from decimal import Decimal

from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone, dateparse

PORTAL = "Voice switch test"
ANSWERED, REFUSED, MENU, NOT_OURS = "442079460990", "442079460991", "442079460992", "442079469999"
CARRIED = "33699980000"
INVALID = "68615567666082"  # Kiribati, 14 digits where 11 are right: a test call, answered with the message and billed


class Command(BaseCommand):
    help = "Create the pretend carrier and client for a test call (--client-port), or check the result (--check)."

    def add_arguments(self, parser):
        parser.add_argument("--client-port", type=int, default=5092,
                            help="Port of the voice switch's pretend client on 127.0.0.1.")
        parser.add_argument("--check", metavar="SINCE",
                            help="Instead: check the call records made since this time (ISO format).")

    def handle(self, *args, **opts):
        from core.environment import is_production
        if is_production():
            raise CommandError("This is the live copy: the pretend carrier and client are refused here.")
        from core.models import Tenant
        from core.tenancy import use_tenant
        call_command("seed_lookups", verbosity=0)
        tenant, _ = Tenant.objects.get_or_create(name=PORTAL, defaults={"company_name": "Voice switch test (fake)"})
        with use_tenant(tenant):
            if opts["check"]:
                return self.verify(opts["check"])
            self.setup(opts["client_port"])
        self.stdout.write(f"ANSWERED={ANSWERED} REFUSED={REFUSED} MENU={MENU} NOT_OURS={NOT_OURS} CARRIED={CARRIED}")

    def setup(self, port):
        from core.models import Country, Currency, PaymentTerms
        from crm.models import Account, OriginationIp, TerminationIp
        from inventory import services
        from inventory.models import BillingGroup, BillingGroupRate, Number
        terms = PaymentTerms.objects.order_by("pk").first()
        sup, _ = Account.objects.get_or_create(title="Pretend carrier", defaults={"is_supplier": True})
        cli, _ = Account.objects.get_or_create(title="Pretend client", defaults={"is_client": True})
        g, made = BillingGroup.objects.get_or_create(
            supplier=sup, title="Test calls", defaults=dict(
                routing_type="voice", country=Country.objects.get(name="United Kingdom"),
                currency=Currency.objects.get(code="GBP"), billing_increment_first=1, billing_increment_next=1))
        if made:
            BillingGroupRate.objects.create(billing_group=g, channel="voice", slot=1, payment_terms=terms,
                                            rate_in=Decimal("0.06"), rate_out=Decimal("0.04"))
        services.add_numbers(g, [ANSWERED, REFUSED, MENU])
        for num in (ANSWERED, MENU):
            n = Number.objects.filter(number=num)
            if not n.filter(allocations__channel="voice", allocations__ends_at__isnull=True).exists():
                services.allocate(n, cli, terms, channels=["voice"])
        # Full stream: calls for numbers that aren't ours go back with the carrier's 503, and are kept.
        Account.objects.filter(pk=sup.pk).update(send_back_sip=503, record_sent_back=True)
        OriginationIp.objects.get_or_create(account=sup, ip="127.0.0.1", defaults={"title": "Pretend carrier"})
        self.menu(Number.objects.get(number=MENU))
        TerminationIp.objects.filter(account=cli).delete()
        TerminationIp.objects.create(account=cli, title="Pretend client on this server", ip=f"127.0.0.1:{port}")
        self.carry_on(sup, cli)
        self.invalid_numbers(sup)

    def invalid_numbers(self, sup):
        """Calls to invalid numbers: the Supplier's own test calls, answered with the message and billed."""
        from crm.models import Account
        from voice.models import Ivr
        Account.objects.filter(pk=sup.pk).update(voice_invalid_ivr=True, voice_invalid_max_minutes=None)
        from django.utils import timezone
        from core.models import Country
        from inventory import ratecards as rc
        kiribati = Country.objects.get(iso2__iexact="KI")
        if not rc.price(sup.pk, rc.IN, kiribati.pk, INVALID, channel=rc.VOICE):
            d = rc.draft_for(sup, rc.IN, channel=rc.VOICE)
            rc.set_line(d, kiribati, None, Decimal("0.0150"))
            rc.publish(d, timezone.now() - timedelta(minutes=1))
        m = Ivr.objects.filter(title="Invalid numbers test").first()
        if not m:
            m = Ivr(title="Invalid numbers test", greeting_text="The number you have dialled is not valid.",
                    tries=1, wait_seconds=1, for_invalid_numbers=True)
            from voice import ivr
            try:
                m.greeting_file = ivr.speak(m.greeting_text, m.voice, self.tenant_id())
            except ivr.AudioProblem:
                pass  # silence plays instead
            m.save()

    def carry_on(self, sup, cli):
        """Calls to France from the pretend carrier are carried on: a dead Client first (cheapest), then
        the pretend client. Only France is on the carrier's card, so the UK number above is still sent back."""
        from django.utils import timezone
        from core.models import Country
        from crm.models import Account, TerminationIp
        from inventory import ratecards as rc
        france = Country.objects.get(name="France")
        dead, _ = Account.objects.get_or_create(title="Pretend dead client", defaults={"is_client": True})
        Account.objects.filter(pk=dead.pk).update(voice_termination=True, client_kind=Account.ROUTE)
        Account.objects.filter(pk=cli.pk).update(voice_termination=True, client_kind=Account.BOTH)
        Account.objects.filter(pk=sup.pk).update(voice_onward=True)
        TerminationIp.objects.filter(account=dead).delete()
        TerminationIp.objects.create(account=dead, title="Nothing listens here", ip="127.0.0.1:5999")
        since = timezone.now() - timedelta(minutes=1)
        for acc, side, rate in ((sup, rc.IN, "0.0200"), (dead, rc.OUT, "0.0100"), (cli, rc.OUT, "0.0150")):
            if rc.price(acc.pk, side, france.pk, CARRIED, channel=rc.VOICE):
                continue
            d = rc.draft_for(acc, side, channel=rc.VOICE)
            rc.set_line(d, france, None, Decimal(rate))
            rc.publish(d, since)

    def menu(self, number):
        """The test phone menu: typed greeting (the computer voice must work), key 1 = the number's
        client, key 9 = voicemail of up to 10 seconds."""
        from voice import ivr
        from voice.models import Ivr, IvrOption
        m = Ivr.objects.filter(title="Test menu").first()
        if not m:
            m = Ivr(title="Test menu", greeting_text="Press 1 for the client, or 9 to leave a message.",
                    invalid_text="")
            m.greeting_file = ivr.speak(m.greeting_text, m.voice, self.tenant_id())
            m.save()
            IvrOption.objects.create(ivr=m, key="1", action=IvrOption.CLIENT, label="Client")
            vm = IvrOption(ivr=m, key="9", action=IvrOption.VOICEMAIL, max_seconds=10,
                           message_text="Leave a message after the tone.")
            vm.message_file = ivr.speak(vm.message_text, m.voice, self.tenant_id())
            vm.save()
            IvrOption.objects.create(ivr=m, key="none", action=IvrOption.HANGUP)
        number.ivr = m
        number.save(update_fields=["ivr"])

    @staticmethod
    def tenant_id():
        from core.tenancy import current_id
        return current_id()

    def verify(self, since):
        from voice.models import Call
        start = dateparse.parse_datetime(since)
        if start is None:
            raise CommandError("--check needs a time like 2026-12-06T10:00:00Z")
        start -= timedelta(seconds=5)
        problems = []
        ok = Call.objects.filter(number_called=ANSWERED, start_stamp__gte=start).order_by("-start_stamp").first()
        if not ok:
            problems.append(f"No call record for {ANSWERED}: the switch didn't post the CDR, or didn't get the call.")
        else:
            self.stdout.write(f"{ANSWERED}: {ok.billsec}s answered, client {ok.client}, SIP {ok.sip_code}, "
                              f"cause {ok.hangup_cause}, due in {ok.due_in} {ok.currency}, due out {ok.due_out}")
            if ok.billsec < 2:
                problems.append(f"{ANSWERED} wasn't answered (billsec {ok.billsec}, cause {ok.hangup_cause}).")
            if not ok.client or ok.due_in <= 0 or ok.due_out <= 0:
                problems.append(f"{ANSWERED} wasn't routed and billed to the pretend client.")
        bad = Call.objects.filter(number_called=REFUSED, start_stamp__gte=start).order_by("-start_stamp").first()
        if not bad:
            problems.append(f"No call record for {REFUSED} (the refused call).")
        else:
            self.stdout.write(f"{REFUSED}: refused with SIP {bad.sip_code}, cause {bad.hangup_cause}")
            if bad.sip_code != 404 or bad.billsec:
                problems.append(f"{REFUSED} should be refused with SIP 404, got {bad.sip_code}.")
        # Full stream: a number that isn't ours goes back with the carrier's own code, 503, and is kept.
        sb = Call.objects.filter(number_called=NOT_OURS, start_stamp__gte=start).order_by("-start_stamp").first()
        if not sb:
            problems.append(f"No call record for {NOT_OURS} (not ours: should be sent back with 503 and kept).")
        else:
            self.stdout.write(f"{NOT_OURS}: sent back with SIP {sb.sip_code} to {sb.supplier}")
            if sb.sip_code != 503 or sb.billsec:
                problems.append(f"{NOT_OURS} should be sent back with SIP 503, got {sb.sip_code}.")
        # Phone menu: key 1 reaches the client (paid only for their part), key 9 leaves a voicemail.
        from voice.models import Voicemail
        menu_calls = list(Call.objects.filter(number_called=MENU, start_stamp__gte=start))
        k1 = next((c for c in menu_calls if c.ivr_key == "1"), None)
        k9 = next((c for c in menu_calls if c.ivr_key == "9"), None)
        if not k1:
            problems.append(f"No phone menu call to {MENU} where key 1 was pressed "
                            f"(keys seen: {[c.ivr_key for c in menu_calls]}).")
        else:
            self.stdout.write(f"{MENU} key 1: {k1.billsec}s answered by the menu, client {k1.client} had "
                              f"{k1.client_seconds}s, due in {k1.due_in}, due out {k1.due_out}")
            if not k1.client or not k1.client_seconds or k1.client_seconds >= k1.billsec or k1.due_out <= 0:
                problems.append(f"{MENU} key 1 wasn't passed to the pretend client and billed for its part only.")
        if not k9:
            problems.append(f"No phone menu call to {MENU} where key 9 (voicemail) was pressed.")
        else:
            vm = Voicemail.objects.filter(call_uuid=k9.uuid).first()
            self.stdout.write(f"{MENU} key 9: {k9.billsec}s, voicemail {'saved, ' + str(vm.seconds) + 's' if vm else 'MISSING'}")
            if not vm:
                problems.append(f"{MENU} key 9 didn't leave a voicemail.")
            if k9.client or k9.due_out:
                problems.append(f"{MENU} key 9 never reached a client, so nothing should be paid out.")
        # Calls to any number: the dead Client fails, the pretend client takes it, both cards price it.
        cc = Call.objects.filter(number_called=CARRIED, start_stamp__gte=start).order_by("-start_stamp").first()
        if not cc:
            problems.append(f"No call record for {CARRIED} (should be carried on to the pretend client).")
        else:
            self.stdout.write(f"{CARRIED}: carried on, {cc.billsec}s answered by {cc.client}, SIP {cc.sip_code}, "
                              f"due in {cc.due_in}, due out {cc.due_out} {cc.currency}")
            if cc.billsec < 2 or not cc.client or cc.client.title != "Pretend client":
                problems.append(f"{CARRIED} should fail over from the dead Client to the pretend client and be "
                                f"answered (got client {cc.client}, {cc.billsec}s, cause {cc.hangup_cause}).")
            if cc.due_in <= 0 or cc.due_out <= 0 or cc.due_out >= cc.due_in:
                problems.append(f"{CARRIED} wasn't billed from the France Calls rate cards.")
        inv = Call.objects.filter(number_called=INVALID, start_stamp__gte=start).order_by("-start_stamp").first()
        if not inv:
            problems.append(f"No call record for {INVALID} (invalid number: answered with the message, kept as Invalid).")
        else:
            self.stdout.write(f"{INVALID}: invalid ({inv.invalid_reason}), SIP {inv.sip_code}, {inv.billsec}s answered, "
                              f"{inv.duration}s long, cause {inv.hangup_cause}")
            if not inv.billsec or not inv.answer_stamp or not inv.invalid_reason or inv.due_in <= 0 or inv.due_out:
                problems.append(f"{INVALID} should be answered with the message, tagged Invalid and billed to the "
                                f"Supplier only (got {inv.billsec}s answered, reason '{inv.invalid_reason}', "
                                f"Money in {inv.due_in}, Money out {inv.due_out}).")
        if problems:
            raise CommandError("Test call failed:\n  " + "\n  ".join(problems))
        self.stdout.write("Test call passed: answered, routed, billed; unknown number refused with 404; number "
                          "that isn't ours sent back with 503; phone menu keys and voicemail work; a call to any number "
                          "failed over from a dead Client to the next and was billed; an invalid number was answered with its message "
                          "and billed to the Supplier.")
