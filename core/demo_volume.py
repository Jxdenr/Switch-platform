"""A lot of realistic-looking test traffic, so a TEST copy can be analysed properly.

Run with `manage.py demo_data --volume` (refused on the live copy, like all demo data). It adds, in one portal:

* Suppliers and Clients with made-up company names, logins and webhooks
* number ranges (billing groups) in 14 countries, with SMS and voice rates, mostly given out to Clients;
  a few Client rates are above what the Supplier pays, so some ranges run at a loss
* Outbound SMS: Suppliers sending to 22 countries (real MCC/MNC and number prefixes), Clients with
  different prices and delivery quality, route plans, and routes that make a loss on purpose
* up to 90 days of SMS to numbers, calls and Outbound SMS with a daily rhythm, weekends, growth over time
  and a few incidents (a Client's webhook down for hours, a Client that stops answering so traffic fails
  over, a delivery dip on one country), all with real SMPP / DLR / GSM MAP / HTTP / SIP / Q.850 codes
* bind up/down history, monthly invoices and statements, balances and top-ups

Running it again only adds the days that are missing up to now (a top-up), so it can be re-run any time to
bring the test copy's traffic up to date. Every row is written in bulk; nothing is sent anywhere.
"""
import random
from collections import defaultdict
from datetime import datetime, time, timedelta, timezone as dt_tz
from decimal import Decimal

from django.conf import settings
from django.db.models import Count, Q, Sum
from django.utils import timezone

from core.models import Country, Currency, PaymentTerms, TimeOfDay
from crm.models import Account, HttpEndpoint, HttpUser, SmppUser
from inventory import services
from inventory.models import BillingGroup, BillingGroupRate, Number
from monitor.models import BindEvent
from sms.models import BlockRule, Message
from voice.billing import billable_seconds
from voice.models import Call
from wholesale.models import (BuyRate, Customer, CustomerUsage, LedgerEntry, Network, NetworkPrefix,
                              OutboundMessage as M, RouteEntry, RoutePlan, SellRate, Vendor, VendorBind)

TAG = "test-volume"  # set on every account this adds, so they're easy to find (and to tell from real ones)
D = Decimal

# iso2, digits in a full number, [(network, MCC, MNC, [prefixes])], typical price we sell Outbound SMS at.
# MCC/MNC and prefixes are the real ones for those networks (portability means a prefix isn't a promise).
COUNTRIES = [
    ("GB", 12, [("EE", "234", "30", ["447700", "447701"]), ("O2", "234", "10", ["447702"]),
                ("Vodafone", "234", "15", ["447703"]), ("Three", "234", "20", ["447704"])], "0.0300"),
    ("DE", 13, [("Telekom", "262", "01", ["49151", "49160", "49170"]), ("Vodafone", "262", "02", ["49152", "49162"]),
                ("O2", "262", "03", ["49157", "49176", "49179"])], "0.0720"),
    ("FR", 11, [("Orange", "208", "01", ["33607", "33608"]), ("SFR", "208", "10", ["33609", "33610"]),
                ("Bouygues", "208", "20", ["33660", "33661"]), ("Free", "208", "15", ["33651", "33652"])], "0.0480"),
    ("ES", 11, [("Movistar", "214", "07", ["34609", "34619"]), ("Vodafone", "214", "01", ["34607", "34617"]),
                ("Orange", "214", "03", ["34656", "34666"])], "0.0550"),
    ("IT", 12, [("TIM", "222", "01", ["39333", "39335"]), ("Vodafone", "222", "10", ["39347", "39349"]),
                ("WindTre", "222", "88", ["39320", "39328"])], "0.0620"),
    ("NL", 11, [("KPN", "204", "08", ["31651", "31653"]), ("Vodafone", "204", "04", ["31654", "31655"]),
                ("Odido", "204", "16", ["31624", "31614"])], "0.0780"),
    ("PL", 11, [("Plus", "260", "01", ["48601"]), ("T-Mobile", "260", "02", ["48602"]),
                ("Orange", "260", "03", ["48501"]), ("Play", "260", "06", ["48790"])], "0.0240"),
    ("US", 11, [("AT&T", "310", "410", ["1214"]), ("T-Mobile", "310", "260", ["1206"]),
                ("Verizon", "311", "480", ["1212"])], "0.0085"),
    ("BR", 13, [("Vivo", "724", "06", ["55119"]), ("Claro", "724", "05", ["55219"]), ("TIM", "724", "04", ["55419"])],
     "0.0210"),
    ("MX", 12, [("Telcel", "334", "020", ["5255"]), ("AT&T", "334", "050", ["5281"])], "0.0340"),
    ("IN", 12, [("Jio", "405", "857", ["9170"]), ("Airtel", "404", "10", ["9198"]), ("Vi", "404", "20", ["9199"])],
     "0.0042"),
    ("ID", 13, [("Telkomsel", "510", "10", ["62811", "62812"]), ("Indosat", "510", "01", ["62815", "62816"]),
                ("XL", "510", "11", ["62817", "62818"])], "0.2900"),
    ("PH", 12, [("Globe", "515", "02", ["63917"]), ("Smart", "515", "03", ["63918", "63919"])], "0.1150"),
    ("NG", 13, [("MTN", "621", "30", ["234803", "234806"]), ("Airtel", "621", "20", ["234802", "234808"]),
                ("Glo", "621", "50", ["234805"])], "0.3100"),
    ("KE", 12, [("Safaricom", "639", "02", ["254722", "254712"]), ("Airtel", "639", "03", ["254733"])], "0.1400"),
    ("ZA", 11, [("Vodacom", "655", "01", ["2782"]), ("MTN", "655", "10", ["2783"]), ("Cell C", "655", "07", ["2784"])],
     "0.0190"),
    ("AE", 12, [("Etisalat", "424", "02", ["97150"]), ("du", "424", "03", ["97155"])], "0.0360"),
    ("SA", 12, [("STC", "420", "01", ["96650"]), ("Mobily", "420", "03", ["96654"]), ("Zain", "420", "04", ["96659"])],
     "0.0440"),
    ("TR", 12, [("Turkcell", "286", "01", ["90532"]), ("Vodafone", "286", "02", ["90542"]),
                ("Turk Telekom", "286", "03", ["90505"])], "0.0160"),
    ("VN", 11, [("Viettel", "452", "04", ["8496", "8498"]), ("Vinaphone", "452", "02", ["8491"]),
                ("MobiFone", "452", "01", ["8490"])], "0.0580"),
    ("PK", 12, [("Jazz", "410", "01", ["92300"]), ("Telenor", "410", "06", ["92345"]), ("Zong", "410", "04", ["92310"])],
     "0.1700"),
    ("EG", 12, [("Vodafone", "602", "02", ["2010"]), ("Orange", "602", "01", ["2012"]), ("Etisalat", "602", "03", ["2011"])],
     "0.1200"),
]
EUROZONE = {"DE", "FR", "ES", "IT", "NL"}

# ---- SMS to numbers (numbers business): Suppliers hand us ranges and send to them; Clients receive.
# name, login style, [(country, network, numbers, sms rate in, voice rate in per minute or None, increments)]
NUMBER_SUPPLIERS = [
    ("Halcyon Mobile", "smpp", [("GB", "Mobile", 600, "0.0180", "0.0400", (60, 60)),
                                ("NL", "KPN", 300, "0.0260", None, None)]),
    ("Tamarind Telecom", "smpp", [("NG", "MTN", 500, "0.0420", "0.1500", (60, 60)),
                                  ("KE", "Safaricom", 300, "0.0350", "0.1100", (60, 60))]),
    ("Quillon Networks", "http", [("DE", "Telekom", 400, "0.0300", None, None),
                                  ("FR", "Orange", 400, "0.0280", "0.0350", (30, 6)),
                                  ("ES", "Movistar", 250, "0.0250", None, None)]),
    ("Sablewire", "smpp", [("ID", "Telkomsel", 500, "0.0150", "0.0900", (60, 60)),
                           ("PH", "Globe", 400, "0.0200", "0.0800", (60, 60))]),
    ("Copperleaf Telecom", "smpp", [("US", "Mobile", 600, "0.0060", "0.0100", (6, 6)),
                                    ("BR", "Vivo", 300, "0.0120", "0.0450", (30, 6))]),
    ("Northgale Messaging", "http", [("PL", "Play", 300, "0.0160", None, None),
                                     ("IT", "TIM", 300, "0.0270", "0.0500", (60, 60))]),
    ("Zephra Telecom", "smpp", [("ZA", "Vodacom", 400, "0.0140", "0.0600", (1, 1))]),
    ("Marlowe Routes", "smpp", [("GB", "Mobile", 400, "0.0170", "0.0380", (60, 60)),
                                ("NG", "Airtel", 300, "0.0400", "0.1400", (60, 60))]),
]
# name, how they receive (http / smpp), share of numbers they get, margin they leave us (1 - rate_out/rate_in);
# a negative margin means they're paid more than the Supplier pays us: that range runs at a loss.
NUMBER_CLIENTS = [
    ("Kinetica SMS", "http", 5, D("0.22")), ("Redfern Voice", "http", 3, D("0.18")),
    ("Solano Telecom", "smpp", 4, D("0.25")), ("Tidewater Messaging", "http", 4, D("0.15")),
    ("Verdant Link", "http", 2, D("-0.08")), ("Isola Connect", "smpp", 3, D("0.30")),
    ("Brisa Mobile", "http", 2, D("0.12")), ("Pelagic Voice", "http", 2, D("0.20")),
]

# ---- Outbound SMS. Suppliers (wholesale.Customer in code) send to us; Clients (wholesale.Vendor) deliver.
# name, plan, markup on our typical price, credit, charge on, [(country, weight)]
OUT_SUPPLIERS = [
    ("Kestrel Messaging", "Standard", D("1.00"), "limit", "accepted",
     [("GB", 30), ("DE", 10), ("FR", 10), ("ES", 6), ("IT", 6), ("NL", 4), ("US", 8)]),
    ("Ardent Carrier", "Standard", D("0.97"), "prepaid", "accepted",
     [("IN", 30), ("ID", 10), ("PH", 8), ("VN", 6), ("PK", 6), ("TR", 6)]),
    ("Vantor SMS", "Premium", D("1.12"), "limit", "delivered",
     [("GB", 15), ("DE", 10), ("AE", 8), ("SA", 8), ("US", 10), ("NL", 5)]),
    ("Ostrava Link", "Standard", D("0.95"), "prepaid", "accepted", [("PL", 20), ("DE", 6), ("TR", 8)]),
    ("Orbis OTP", "Premium", D("1.08"), "limit", "delivered",
     [("NG", 12), ("KE", 8), ("ZA", 8), ("EG", 6), ("BR", 10), ("MX", 8)]),
    ("Lantern Apps", "Standard", D("0.99"), "prepaid", "accepted",
     [("BR", 12), ("MX", 10), ("US", 10), ("IN", 15), ("ID", 5)]),
    ("Cobalt Verify", "Split", D("1.04"), "limit", "accepted",
     [("GB", 10), ("FR", 8), ("ES", 8), ("IT", 8), ("NG", 6), ("PH", 6), ("VN", 4)]),
]
# name, route type, price vs our typical sell (so >1 costs more than we usually charge), delivered share,
# receipt delay (s, min..max), countries (None = all)
OUT_CLIENTS = [
    ("Meridian Direct", "Direct", D("0.70"), 0.95, (2, 12), {"GB", "DE", "FR", "ES", "IT", "NL", "PL", "US", "TR"}),
    ("Brightwave Telecom", "Direct", D("0.78"), 0.93, (3, 18), None),
    ("Corvus Wholesale", "SIM", D("0.55"), 0.81, (8, 60), {"IN", "ID", "PH", "VN", "PK", "NG", "KE", "EG", "BR", "MX"}),
    ("Aldwych Premium", "Premium", D("0.92"), 0.97, (1, 6), None),
    ("Fennick Routes", "Direct (claimed)", D("0.62"), 0.94, (0.2, 0.6), {"GB", "DE", "FR", "AE", "SA", "ZA", "US"}),
    ("Saltmarsh Global", "Direct", D("0.85"), 0.90, (4, 25), None),
]
# Routes priced above what Suppliers pay, on purpose (carriers run some lanes at a loss to keep a customer).
LOSS_LANES = {("Aldwych Premium", "NG"): D("1.10"), ("Aldwych Premium", "ID"): D("1.06"),
              ("Saltmarsh Global", "PK"): D("1.04")}

BRANDS = ["Google", "WhatsApp", "Telegram", "TikTok", "Microsoft", "Amazon", "Uber", "Facebook", "Apple", "Bolt",
          "Binance", "Steam", "Discord", "Signal", "Instagram", "Snapchat", "PayPal", "Revolut", "Tinder", "Viber"]
TEXTS = ["<#> Your {b} code is {c}. Don't share it with anyone.", "{c} is your {b} verification code",
         "{b}: your login code is {c}", "Use {c} to verify your {b} account", "{b} code: {c}. Valid for 10 minutes."]

# ---- Calls carried on (voice termination): Outbound Suppliers also send us calls to any number, and we carry
# them on to route Clients. supplier, country, client, rate in and rate out per minute, share of carried calls,
# answer-rate factor. One lane runs below cost on purpose, one answers badly.
CARRIED = [
    ("Kestrel Messaging", "GB", "Meridian Direct", "0.0095", "0.0062", 22, 1.0),
    ("Kestrel Messaging", "DE", "Brightwave Telecom", "0.0180", "0.0131", 12, 1.0),
    ("Kestrel Messaging", "US", "Fennick Routes", "0.0060", "0.0041", 14, 0.95),
    ("Ardent Carrier", "IN", "Corvus Wholesale", "0.0210", "0.0168", 16, 0.8),
    ("Ardent Carrier", "PH", "Saltmarsh Global", "0.1150", "0.0990", 6, 0.85),
    ("Vantor SMS", "AE", "Aldwych Premium", "0.1900", "0.1450", 8, 1.0),
    ("Orbis OTP", "NG", "Aldwych Premium", "0.1350", "0.1420", 10, 1.0),   # below cost on purpose
    ("Orbis OTP", "KE", "Corvus Wholesale", "0.1100", "0.0790", 6, 0.55),  # answers badly
    ("Cobalt Verify", "FR", "Meridian Direct", "0.0220", "0.0161", 6, 1.0),
]
CARRIED_SHARE = 0.6  # carried-on calls a day, as a share of calls to our numbers

# Why a call ended: (FreeSWITCH cause, Q.850, SIP, weight)
CALL_CAUSES = [("NORMAL_CLEARING", 16, 200, 64), ("NO_ANSWER", 19, 480, 12), ("USER_BUSY", 17, 486, 9),
               ("ORIGINATOR_CANCEL", 487, 487, 6), ("CALL_REJECTED", 21, 603, 3),
               ("NORMAL_TEMPORARY_FAILURE", 41, 503, 3), ("UNALLOCATED_NUMBER", 1, 404, 2),
               ("RECOVERY_ON_TIMER_EXPIRE", 102, 408, 1)]
# Receipt failures: (status, stat, err, GSM MAP error behind it)
FAILS = [(M.UNDELIVERED, "UNDELIV", "001", 1), (M.UNDELIVERED, "UNDELIV", "027", 27),
         (M.UNDELIVERED, "UNDELIV", "013", 13), (M.EXPIRED, "EXPIRED", "027", 27),
         (M.EXPIRED, "EXPIRED", "031", 31), (M.REJECTED, "REJECTD", "011", 11), (M.UNDELIVERED, "UNDELIV", "034", 34)]
FAIL_W = [30, 22, 6, 18, 6, 10, 8]
# Hour-of-day traffic shape (UTC), quiet at night, busiest late morning to evening.
HOURS = [2, 1.5, 1, 1, 1.2, 2, 3.5, 5.5, 7, 8, 8.5, 8.5, 8.5, 8, 8, 8, 8.5, 8.5, 8, 7, 6, 5, 4, 3]


def _bulk(model, rows):
    """Insert many rows of the portal open now. The normal manager looks up every parent's portal per row
    (one query each), which made seeding ~15x slower; every parent here was read inside this portal."""
    from core.tenancy import current_id
    tid = current_id()
    for r in rows:
        r.tenant_id = tid
    model.unscoped.bulk_create(rows, batch_size=2000)


def _company_slug(name):
    return "".join(ch for ch in name.lower() if ch.isalnum())[:10]


class Volume:
    def __init__(self, out, days=90, sms_per_day=6000, out_per_day=12000, calls_per_day=1500, seed=2026):
        self.out, self.days = out, days
        self.per_day = {"sms": sms_per_day, "out": out_per_day, "calls": calls_per_day}
        self.rnd = random.Random(seed)
        self.now = timezone.now()
        self.after = None

    def log(self, text):
        self.out.write(text)
        self.out.flush() if hasattr(self.out, "flush") else None

    # ------------------------------------------------------------------ setup (safe to run again)
    def run(self):
        self.lookups()
        self.number_side()
        self.outbound_side()
        start = self.start_day()
        if start is None:
            self.log("Traffic is already up to date (nothing missing up to now).")
        else:
            self.log(f"Adding traffic from {start:%d %b %Y} to now ...")
            self.traffic(start)
        self.carried_on()
        self.binds()
        self.money()
        self.documents()
        self.log("Done.")

    def lookups(self):
        self.terms = {t.title: t for t in PaymentTerms.objects.all()}
        self.all_times = TimeOfDay.objects.get(title="All Times")
        self.cur = {c.code: c for c in Currency.objects.filter(code__in=["GBP", "EUR", "USD"])}
        self.country = {c.iso2: c for c in Country.objects.filter(iso2__in=[c[0] for c in COUNTRIES])}
        self.prefix_net = []  # (prefix, country, network) longest first
        for iso, _len, nets, _price in COUNTRIES:
            for name, mcc, mnc, prefixes in nets:
                n, _ = Network.objects.get_or_create(mcc=mcc, mnc=mnc,
                                                     defaults={"country": self.country[iso], "name": name})
                for p in prefixes:
                    NetworkPrefix.objects.get_or_create(prefix=p, defaults={"network": n})
                    self.prefix_net.append((p, iso, n))
        self.prefix_net.sort(key=lambda x: -len(x[0]))
        self.length = {iso: ln for iso, ln, _n, _p in COUNTRIES}
        self.base_price = {iso: D(p) for iso, _l, _n, p in COUNTRIES}

    def account(self, name, **flags):
        a, created = Account.objects.get_or_create(title=name, defaults={
            "currency": self.cur["GBP"], "payment_terms": self.terms["30/45"], "tags": TAG,
            "billing_email": f"billing@{_company_slug(name)}.example.com", "auto_statements": True, **flags})
        changed = {k: v for k, v in flags.items() if v and not getattr(a, k)}
        if changed:
            Account.objects.filter(pk=a.pk).update(**changed)
            for k, v in changed.items():
                setattr(a, k, v)
        if created:
            Account.objects.filter(pk=a.pk).update(created_at=self.now - timedelta(days=self.days + self.rnd.randint(5, 60)))
        return a

    def number_side(self):
        self.groups = []  # dicts: group, supplier, iso, numbers(list of (pk, number, client_id)), weights
        self.sup_login = {}
        clients = []
        for name, via, share, margin in NUMBER_CLIENTS:
            c = self.account(name, is_client=True)
            slug = _company_slug(name)
            if via == "http":
                HttpEndpoint.objects.get_or_create(account=c, title="Inbound webhook",
                                                   defaults={"url": f"https://sms.{slug}.example.com/inbound"})
            else:
                SmppUser.objects.get_or_create(username=f"tv{slug}"[:16], defaults={
                    "account": c, "title": f"{name} receiver", "password": "tvpass1", "role": SmppUser.CLIENT,
                    "ip": "198.51.100.40"})
            clients.append((c, share, margin, via))
        self.number_clients = clients
        for si, (name, via, ranges) in enumerate(NUMBER_SUPPLIERS):
            s = self.account(name, is_supplier=True)
            slug = _company_slug(name)
            if via == "smpp":
                login, _ = SmppUser.objects.get_or_create(username=f"tvs{slug}"[:16], defaults={
                    "account": s, "title": f"{name} bind", "password": "tvpass1", "ip": f"203.0.113.{60 + si}"})
                self.sup_login[s.pk] = ("smpp", login)
            else:
                login, _ = HttpUser.objects.get_or_create(account=s, title=f"{name} HTTP API",
                                                          defaults={"ip": f"203.0.113.{60 + si}"})
                self.sup_login[s.pk] = ("http", login)
            for gi, (iso, network, count, sms_in, voice_in, incr) in enumerate(ranges):
                country = self.country[iso]
                cur = self.cur["GBP"] if iso == "GB" else self.cur["EUR"] if iso in EUROZONE else self.cur["USD"]
                title = f"{country.name} {network} ({name.split()[0]})"
                g, created = BillingGroup.objects.get_or_create(supplier=s, title=title, defaults={
                    "country": country, "currency": cur, "network": network,
                    "routing_type": "both" if voice_in else "sms",
                    "billing_increment_first": incr[0] if incr else 1, "billing_increment_next": incr[1] if incr else 1})
                if created:
                    rin = D(sms_in)
                    BillingGroupRate.objects.create(billing_group=g, channel="sms", slot=1, time_of_day=self.all_times,
                                                    payment_terms=self.terms["30/45"], rate_in=rin,
                                                    rate_out=(rin * D("0.8")).quantize(D("0.00001")))
                    if voice_in:
                        vin = D(voice_in)
                        BillingGroupRate.objects.create(billing_group=g, channel="voice", slot=1,
                                                        time_of_day=self.all_times, payment_terms=self.terms["30/45"],
                                                        rate_in=vin, rate_out=(vin * D("0.8")).quantize(D("0.00001")))
                    self.fill_range(g, iso, network, count, si * 10 + gi, clients, voice_in is not None)
                self.groups.append(self.group_info(g, s))
        BlockRule.objects.get_or_create(scope="all", rule_type="sender", value="PromoBlast",
                                        defaults={"reason": "Marketing spam to our numbers (test data)"})
        self.block_rule = BlockRule.objects.filter(rule_type="sender", value="PromoBlast").first()

    def fill_range(self, g, iso, network, count, seq, clients, voice):
        """Add `count` numbers in one block and give about 80% of them out to Clients."""
        prefixes = [p for p, ciso, n in self.prefix_net if ciso == iso and (network in (n.name, "Mobile"))]
        prefix = prefixes[seq % len(prefixes)] if prefixes else next(p for p, ciso, _ in self.prefix_net if ciso == iso)
        width = self.length[iso] - len(prefix)
        base = int(prefix + str(self.rnd.randint(1, 8)) + "0" * (width - 1)) + seq * 5000
        nums = [str(base + k) for k in range(count)]
        services.add_numbers(g, nums, via="system")
        numbers = list(Number.objects.filter(billing_group=g).order_by("number"))
        given = numbers[: int(len(numbers) * 0.8)]
        # 2 or 3 Clients per range, by their share
        picks = self.rnd.sample(clients, k=3 if len(given) > 300 else 2)
        total = sum(sh for _c, sh, _m, _v in picks)
        at = 0
        rates = {r.channel: r for r in g.rates.all()}
        for c, sh, margin, _via in picks:
            chunk = given[at: at + int(len(given) * sh / total)]
            at += len(chunk)
            for ch in (["sms", "voice"] if voice else ["sms"]):
                rate_out = (rates[ch].rate_in * (1 - margin)).quantize(D("0.00001"))
                services.allocate(chunk, c, self.terms["30/45"], channels=[ch], via="system", rates=[dict(
                    slot=1, payment_terms=self.terms["30/45"], time_of_day=self.all_times, rate_out=rate_out)])

    def group_info(self, g, s):
        from inventory.models import Allocation, AllocationRate
        rates = {r.channel: r for r in g.rates.all()}
        nums = list(Number.objects.filter(billing_group=g).values_list("pk", "number"))
        num_ids = [pk for pk, _n in nums]
        alloc = {(n, ch): (pk, client) for pk, n, ch, client in Allocation.objects.filter(
            number_id__in=num_ids, ends_at__isnull=True).values_list("pk", "number_id", "channel", "client_id")}
        ar = dict(AllocationRate.objects.filter(allocation_id__in=[v[0] for v in alloc.values()])
                  .values_list("allocation_id", "rate_out"))
        out = {"group": g, "supplier": s, "iso": g.country.iso2, "currency": g.currency.code, "rates": rates,
               "numbers": [], "voice": g.routing_type in ("voice", "both")}
        for pk, number in nums:
            sa, va = alloc.get((pk, "sms")), alloc.get((pk, "voice"))
            out["numbers"].append((pk, number, sa[1] if sa else None, ar.get(sa[0]) if sa else None,
                                   va[1] if va else None, ar.get(va[0]) if va else None))
        return out

    def outbound_side(self):
        plans = {}
        for title, mode in (("Standard", RoutePlan.LCR), ("Premium", RoutePlan.PRIORITY), ("Split", RoutePlan.LCR)):
            plans[title], _ = RoutePlan.objects.get_or_create(title=title, defaults={"mode": mode})
        self.vendors = []
        for vi, (name, kind, price, ok, delay, isos) in enumerate(OUT_CLIENTS):
            a = self.account(name, is_client=True)
            Vendor.objects.get_or_create(account=a, defaults={"route_type": kind})
            a.make_route()
            bind, _ = VendorBind.objects.get_or_create(account=a, title=f"{name} SMSC", defaults={
                "host": f"203.0.113.{120 + vi}", "port": 2775, "username": f"konekta{vi}", "password": "tvpass1",
                "tps": self.rnd.choice([50, 100, 200])})
            buy = {}
            for iso in (isos or self.base_price):
                factor = LOSS_LANES.get((name, iso), price * D(str(round(self.rnd.uniform(0.95, 1.05), 3))))
                rate = (self.base_price[iso] * factor).quantize(D("0.00001"))
                BuyRate.objects.get_or_create(account=a, country=self.country[iso], network=None, defaults={"rate": rate})
                buy[iso] = BuyRate.objects.get(account=a, country=self.country[iso], network=None).rate
            self.vendors.append({"account": a, "bind": bind, "ok": ok, "delay": delay, "buy": buy, "name": name})
        # Route entries: Standard = cheapest first, Premium = best quality first, Split = top two.
        for iso in self.base_price:
            able = [v for v in self.vendors if iso in v["buy"]]
            cheap = sorted(able, key=lambda v: v["buy"][iso])
            good = sorted(able, key=lambda v: -v["ok"])
            for plan, order in (("Standard", cheap[:3]), ("Premium", good[:3]), ("Split", cheap[:2])):
                for prio, v in enumerate(order, 1):
                    RouteEntry.objects.get_or_create(plan=plans[plan], vendor=v["account"], country=self.country[iso],
                                                     defaults={"priority": prio})
        self.customers = []
        for ci, (name, plan, markup, credit, charge, mix) in enumerate(OUT_SUPPLIERS):
            a = self.account(name, is_supplier=True)
            c, _ = Customer.objects.get_or_create(account=a, defaults={
                "route_plan": plans[plan], "charge_on": charge, "allow_loss": True,
                "credit_mode": Customer.CREDIT_LIMIT if credit == "limit" else Customer.CREDIT_PREPAID,
                "credit_limit": 2000 if credit == "limit" else 0, "low_balance_alert": 100})
            sell = {}
            for iso, _w in mix:
                rate = (self.base_price[iso] * markup).quantize(D("0.00001"))
                SellRate.objects.get_or_create(account=a, country=self.country[iso], network=None, defaults={"rate": rate})
                sell[iso] = SellRate.objects.get(account=a, country=self.country[iso], network=None).rate
            login, _ = SmppUser.objects.get_or_create(username=f"tvo{_company_slug(name)}"[:16], defaults={
                "account": a, "title": f"{name} live", "password": "tvpass1", "role": SmppUser.WHOLESALE,
                "ip": f"192.0.2.{30 + ci}"})
            entries = defaultdict(list)
            for e in RouteEntry.objects.filter(plan=c.route_plan).order_by("priority"):
                entries[e.country_id].append(e.vendor_id)
            self.customers.append({"account": a, "customer": c, "sell": sell, "mix": mix, "login": login,
                                   "charge": charge, "plan": plan, "routes": entries})

    # ------------------------------------------------------------------ traffic
    def start_day(self):
        """First day with no volume traffic yet (None = up to date)."""
        first = (self.now - timedelta(days=self.days)).date()
        sup_ids = [g["supplier"].pk for g in self.groups]
        last = Message.objects.filter(supplier_id__in=sup_ids).order_by("-received_at").values_list(
            "received_at", flat=True).first()
        if last and last > self.now - timedelta(minutes=30):
            return None
        self.after = last  # a top-up carries on from the last message, so nothing is doubled
        return max(first, last.astimezone(dt_tz.utc).date()) if last else first

    def day_factor(self, day):
        age = (self.now.date() - day).days
        growth = 1 - 0.45 * age / max(self.days, 1)  # traffic has grown over the period
        weekend = 0.72 if day.weekday() >= 5 else 1.0
        return growth * weekend * self.rnd.uniform(0.9, 1.1)

    def moments(self, day, n):
        """n times on one day following the hour shape, never after now."""
        start = timezone.make_aware(datetime.combine(day, time()), dt_tz.utc)
        hours = self.rnd.choices(range(24), weights=HOURS, k=n)
        out = [start + timedelta(hours=h, seconds=self.rnd.random() * 3600) for h in hours]
        return sorted(t for t in out if t < self.now and (self.after is None or t > self.after))

    def traffic(self, first):
        # Incidents, placed relative to today so every run has them in the recent past.
        today = self.now.date()
        self.incidents = {
            "webhook_down": (today - timedelta(days=9), 14, 19, "Tidewater Messaging"),  # HTTP 503 for 5 hours
            "client_silent": (today - timedelta(days=23), 8, 13, "Brightwave Telecom"),  # stops answering submit_sm
            "dlr_dip": (today - timedelta(days=12), "NG", "Corvus Wholesale"),  # delivery falls on Nigeria
            "spike": (today - timedelta(days=4), "Lantern Apps"),  # a supplier triples its volume for a day
        }
        day = first
        totals = defaultdict(int)
        while day <= today:
            f = self.day_factor(day)
            totals["sms"] += self.sms_day(day, int(self.per_day["sms"] * f))
            totals["calls"] += self.calls_day(day, int(self.per_day["calls"] * f))
            totals["out"] += self.out_day(day, int(self.per_day["out"] * f))
            if day.day == 1 or day == today:
                self.log(f"  {day:%d %b}: {totals['sms']:,} SMS to numbers, {totals['calls']:,} calls, "
                         f"{totals['out']:,} Outbound SMS so far")
            day += timedelta(days=1)
        for g in self.groups:
            BillingGroup.objects.filter(pk=g["group"].pk).update(last_used=self.now - timedelta(minutes=self.rnd.randint(1, 30)))

    def _otp(self):
        b = self.rnd.choice(BRANDS)
        return b, self.rnd.choice(TEXTS).format(b=b, c=self.rnd.randint(100000, 999999))

    def sms_day(self, day, n):
        rnd = self.rnd
        wd, wh0, wh1, wclient = self.incidents["webhook_down"]
        wclient_id = Account.objects.filter(title=wclient).values_list("pk", flat=True).first()
        weights = [len(g["numbers"]) * (2.5 if g["iso"] in ("GB", "NG", "ID") else 1) for g in self.groups]
        endpoints = {e.account_id: e.pk for e in HttpEndpoint.objects.filter(enabled=True)}
        binds = {u.account_id: u.pk for u in SmppUser.objects.filter(role=SmppUser.CLIENT, enabled=True)}
        rows = []
        for at in self.moments(day, n):
            g = rnd.choices(self.groups, weights=weights)[0]
            via, login = self.sup_login[g["supplier"].pk]
            r = rnd.random()
            pk, number, client_id, rate_out, _vc, _vr = rnd.choice(g["numbers"])
            brand, body = self._otp()
            m = Message(received_at=at, supplier=g["supplier"], source=brand, destination=number, body=body,
                        registered_delivery=rnd.random() < 0.3, number_id=pk, billing_group=g["group"],
                        currency=g["currency"], payment_terms="30/45", rate_in=g["rates"]["sms"].rate_in)
            if via == "smpp":
                m.smpp_user, m.supplier_code = login, "smpp:0x00"
                m.source_ton, m.source_npi, m.dest_ton, m.dest_npi = 5, 0, 1, 1
            else:
                m.http_user, m.supplier_code = login, "http:200"
            if r < 0.004:  # a number we don't hold in this range
                m.number, m.billing_group, m.currency, m.rate_in = None, None, "", 0
                m.destination = number[:-3] + f"{rnd.randint(0, 999):03d}"
                m.status, m.last_error, m.rate_out = Message.NO_ROUTE, "Number not found", 0
                m.supplier_code = "smpp:0x0B" if via == "smpp" else "http:404"
            elif r < 0.006 and self.block_rule:
                m.source, m.body = "PromoBlast", "Big sale today only! Reply STOP to opt out"
                m.status, m.block_rule, m.rate_out = Message.BLOCKED, self.block_rule, 0
                m.last_error = f"Blocked by rule: {self.block_rule}"
            elif not client_id:
                m.status, m.last_error, m.rate_out = Message.NO_ROUTE, "Number not allocated", 0
            else:
                m.client_id, m.rate_out = client_id, rate_out or 0
                if client_id in endpoints:
                    m.http_endpoint_id = endpoints[client_id]
                    ok_code, fail = "http:200", rnd.choice(["http:503", "http:503", "http:500", "http:502", "net:timeout"])
                else:
                    m.client_bind_id = binds.get(client_id)
                    ok_code, fail = "smpp:0x00", rnd.choice(["smpp:0x58", "smpp:0x08", "net:noresp"])
                down = client_id == wclient_id and day == wd and wh0 <= at.hour < wh1
                if down:
                    fail = "http:503"
                failed = down and rnd.random() < 0.85 or rnd.random() < 0.012
                m.forward_attempts = settings.FORWARD_MAX_ATTEMPTS if failed else 1
                m.last_attempt_at = at + timedelta(milliseconds=rnd.randint(80, 900))
                if failed:
                    m.status, m.client_code = Message.FAILED, fail
                    m.last_error = {"http:503": "HTTP 503: Service Unavailable", "http:500": "HTTP 500: Internal Server Error",
                                    "http:502": "HTTP 502: Bad Gateway", "net:timeout": "ReadTimeout: no answer in 10s",
                                    "smpp:0x58": "Client answered 0x58 throttled", "smpp:0x08": "Client answered 0x08 system error",
                                    "net:noresp": "No submit_sm_resp from the client in 30s"}[fail]
                else:
                    m.status, m.client_code, m.forwarded_at = Message.FORWARDED, ok_code, m.last_attempt_at
            rows.append(m)
        _bulk(Message, rows)
        return len(rows)

    def calls_day(self, day, n):
        rnd = self.rnd
        groups = [g for g in self.groups if g["voice"]]
        if not groups:
            return 0
        weights = [len(g["numbers"]) for g in groups]
        rows = []
        for at in self.moments(day, n):
            g = rnd.choices(groups, weights=weights)[0]
            pk, number, _sc, _sr, client_id, rate_out = rnd.choice(g["numbers"])
            asr_bad = g["iso"] in ("NG", "ID")  # these ranges answer less often
            cause, q850, sip = rnd.choices([c[:3] for c in CALL_CAUSES],
                                           weights=[w * (0.75 if asr_bad and c[0] == "NORMAL_CLEARING" else 1)
                                                    for *c, w in CALL_CAUSES])[0]
            if not client_id:
                cause, q850, sip = "UNALLOCATED_NUMBER", 1, 404
            ring = rnd.randint(2, 18)
            billsec = int(rnd.lognormvariate(4.2, 0.9)) + 1 if cause == "NORMAL_CLEARING" else 0
            billsec = min(billsec, 3600)
            first, nxt = g["group"].billing_increment_first, g["group"].billing_increment_next
            bill = billable_seconds(billsec, first, nxt)
            rin = g["rates"]["voice"].rate_in
            rout = (rate_out or 0) if client_id else D(0)
            mins = D(bill) / 60
            rows.append(Call(
                uuid=f"tv-{at:%Y%m%d%H%M%S}-{rnd.getrandbits(48):012x}", start_stamp=at,
                answer_stamp=at + timedelta(seconds=ring) if billsec else None,
                end_stamp=at + timedelta(seconds=ring + billsec), duration=ring + billsec, billsec=billsec,
                billable_seconds=bill, pdd_ms=rnd.randint(700, 4200), number_called=number,
                caller_id=f"{rnd.choice(['44', '49', '33', '1', '234', '62'])}{rnd.randint(10 ** 8, 10 ** 9 - 1)}",
                from_ip=f"203.0.113.{60 + NUMBER_SUPPLIERS.index(next(s for s in NUMBER_SUPPLIERS if s[0] == g['supplier'].title))}",
                hangup_cause=cause, hangup_cause_q850=q850, sip_code=sip,
                sip_hangup_disposition=rnd.choice(["send_bye", "recv_bye"]) if billsec else "send_refuse",
                mos_in=D(str(round(rnd.uniform(3.4, 4.4), 2))) if billsec else None,
                number_id=pk, billing_group=g["group"], country_id=g["group"].country_id, supplier=g["supplier"],
                client_id=client_id,
                service="Route" if client_id else "", currency=g["currency"], payment_terms="30/45",
                rate_in=rin, rate_out=rout, due_in=(rin * mins).quantize(D("0.00001")),
                due_out=(rout * mins).quantize(D("0.00001"))))
        _bulk(Call, rows)
        return len(rows)

    def carried_on(self):
        """Calls to any number that Suppliers send us and we carry on to route Clients (the voice routes
        product, kept apart from calls to our numbers). Has its own cursor, so a test copy filled before this
        existed gets the whole period on the next run, and later runs only top up."""
        accs = {a.title: a for a in Account.objects.filter(title__in={c[0] for c in CARRIED} | {c[2] for c in CARRIED})}
        if len(accs) < len({c[0] for c in CARRIED} | {c[2] for c in CARRIED}):
            return
        Account.objects.filter(title__in={c[0] for c in CARRIED}).update(voice_onward=True)
        Account.objects.filter(title__in={c[2] for c in CARRIED}).update(voice_termination=True)
        last = Call.objects.filter(uuid__startswith="tvc-").order_by("-start_stamp").values_list(
            "start_stamp", flat=True).first()
        if last and last > self.now - timedelta(minutes=30):
            return
        keep_after, self.after = self.after, last
        day = max((self.now - timedelta(days=self.days)).date(), last.astimezone(dt_tz.utc).date()) if last \
            else (self.now - timedelta(days=self.days)).date()
        total = 0
        while day <= self.now.date():
            total += self.carried_day(day, int(self.per_day["calls"] * CARRIED_SHARE * self.day_factor(day)), accs)
            day += timedelta(days=1)
        self.after = keep_after
        self.log(f"  {total:,} calls carried on to route Clients")

    def carried_day(self, day, n, accs):
        rnd = self.rnd
        rows = []
        for at in self.moments(day, n):
            sup, iso, cli, rin, rout, _w, answers = rnd.choices(CARRIED, weights=[c[5] for c in CARRIED])[0]
            cause, q850, sip = rnd.choices([c[:3] for c in CALL_CAUSES],
                                           weights=[w * (answers if c[0] == "NORMAL_CLEARING" else 1)
                                                    for *c, w in CALL_CAUSES])[0]
            ring = rnd.randint(2, 14)
            billsec = min(int(rnd.lognormvariate(4.0, 0.9)) + 1, 3600) if cause == "NORMAL_CLEARING" else 0
            bill = billable_seconds(billsec, 6, 6)
            mins = D(bill) / 60
            prefix = next(p for p, i, _n in self.prefix_net if i == iso)
            number = prefix + "".join(str(rnd.randint(0, 9)) for _ in range(max(self.length[iso] - len(prefix), 4)))
            rin, rout = D(rin), D(rout)
            rows.append(Call(
                uuid=f"tvc-{at:%Y%m%d%H%M%S}-{rnd.getrandbits(48):012x}", start_stamp=at,
                answer_stamp=at + timedelta(seconds=ring) if billsec else None,
                end_stamp=at + timedelta(seconds=ring + billsec), duration=ring + billsec, billsec=billsec,
                billable_seconds=bill, pdd_ms=rnd.randint(900, 3800), number_called=number,
                caller_id=f"{rnd.choice(['44', '49', '33', '1', '91'])}{rnd.randint(10 ** 8, 10 ** 9 - 1)}",
                from_ip=f"192.0.2.{30 + [c[0] for c in OUT_SUPPLIERS].index(sup)}",
                hangup_cause=cause, hangup_cause_q850=q850, sip_code=sip,
                sip_hangup_disposition=rnd.choice(["send_bye", "recv_bye"]) if billsec else "send_refuse",
                mos_in=D(str(round(rnd.uniform(3.5, 4.4), 2))) if billsec else None,
                supplier=accs[sup], client=accs[cli], service="Carried on", country=self.country[iso],
                currency="GBP", rate_in=rin, rate_out=rout, due_in=(rin * mins).quantize(D("0.00001")),
                due_out=(rout * mins).quantize(D("0.00001"))))
        _bulk(Call, rows)
        return len(rows)

    def lookup(self, number):
        for p, iso, net in self.prefix_net:
            if number.startswith(p):
                return net
        return None

    def out_day(self, day, n):
        rnd = self.rnd
        sd, s0, s1, silent_name = self.incidents["client_silent"]
        dd, d_iso, dip_name = self.incidents["dlr_dip"]
        spike_day, spike_name = self.incidents["spike"]
        weights = [3, 4, 2, 1.2, 1.6, 2.2, 1.5]
        if day == spike_day:
            weights[[c["account"].title for c in self.customers].index(spike_name)] *= 3
        by_pk = {v["account"].pk: v for v in self.vendors}
        rows = []
        for at in self.moments(day, n):
            c = rnd.choices(self.customers, weights=weights)[0]
            iso = rnd.choices([i for i, _ in c["mix"]], weights=[w for _, w in c["mix"]])[0]
            country = self.country[iso]
            prefix, _i, net = rnd.choice([x for x in self.prefix_net if x[1] == iso])
            dest = prefix + "".join(str(rnd.randint(0, 9)) for _ in range(self.length[iso] - len(prefix)))
            brand, body = self._otp()
            m = M(created_at=at, customer=c["account"], smpp_user=c["login"], source=brand, source_ton=5,
                  destination=dest, body=body, payload=body.encode(), country=country, network=net,
                  sell_rate=c["sell"][iso], charge_on=c["charge"], registered_delivery=1, answer_code="smpp:0x00")
            r = rnd.random()
            if r < 0.006:
                m.status, m.answer_code = M.REFUSED, "smpp:0x45"
                m.reason = rnd.choice(["Not enough credit", f"Duplicate: same text to this number in the last 5 min"])
                m.charged, m.sell_rate = 0, m.sell_rate
                rows.append(m)
                continue
            if r < 0.009:
                m.status, m.answer_code, m.reason = M.REFUSED, "smpp:0x0B", "Destination is not a valid international number"
                m.destination, m.country, m.network = dest[:6], None, None
                rows.append(m)
                continue
            order = [by_pk[v] for v in c["routes"].get(country.pk, []) if v in by_pk]
            if not order:
                m.status, m.answer_code, m.reason = M.REFUSED, "smpp:0x45", f"No route to {country}"
                rows.append(m)
                continue
            # Mostly the first route; split plans share the top two.
            v = order[0] if c["plan"] != "Split" else rnd.choice(order[:2])
            if c["plan"] != "Split" and len(order) > 1 and rnd.random() < 0.08:
                v = order[1]
            tried = []
            if v["name"] == silent_name and day == sd and s0 <= at.hour < s1 and len(order) > 1:
                # The client stopped answering: the attempt times out and the next client gets it.
                tried.append({"vendor": v["account"].pk, "bind": v["bind"].pk, "error": "No submit_sm_resp in 30s",
                              "code": "net:noresp", "at": at.isoformat(timespec="seconds"), "retry": False})
                v = next(o for o in order if o is not v)
            elif rnd.random() < 0.01 and len(order) > 1:
                tried.append({"vendor": v["account"].pk, "bind": v["bind"].pk, "error": "Client answered 0x58",
                              "code": "smpp:0x58", "at": at.isoformat(timespec="seconds"), "retry": False})
                v = next(o for o in order if o is not v)
            m.tried = tried
            m.vendor, m.vendor_bind = v["account"], v["bind"]
            m.buy_rate = v["buy"][iso]
            m.vendor_code = "smpp:0x00"
            m.vendor_message_id = f"{rnd.getrandbits(40):x}"
            m.submitted_at = at + timedelta(milliseconds=rnd.randint(40, 900) + (30000 if tried and tried[0]["code"] == "net:noresp" else 0))
            ok = v["ok"] * (0.97 if iso in ("NG", "PK", "ID", "EG") else 1)
            if v["name"] == dip_name and day == dd and iso == d_iso:
                ok = 0.48
            if m.submitted_at > self.now - timedelta(seconds=90):
                m.status = M.SUBMITTED
            elif rnd.random() < 0.006:
                m.status, m.stat, m.no_receipt = M.UNKNOWN, "UNKNOWN", True
                m.reason = f"No receipt from route within {settings.WHOLESALE_DLR_TIMEOUT_HOURS}h"
                m.done_at = m.submitted_at + timedelta(hours=settings.WHOLESALE_DLR_TIMEOUT_HOURS)
                if m.done_at > self.now:
                    m.status, m.stat, m.no_receipt, m.reason, m.done_at = M.SUBMITTED, "", False, "", None
            else:
                lo, hi = v["delay"]
                done = m.submitted_at + timedelta(seconds=rnd.uniform(lo, hi) * (1 if rnd.random() > 0.05 else 20))
                if done > self.now:
                    m.status = M.SUBMITTED
                else:
                    if rnd.random() < ok:
                        m.status, m.stat, m.err = M.DELIVERED, "DELIVRD", "000"
                    else:
                        m.status, m.stat, m.err, mapc = rnd.choices(FAILS, weights=FAIL_W)[0]
                        m.network_error = f"3:{mapc}"
                    m.done_at = m.dlr_received_at = done
                    m.dlr_raw = (f"id:{m.vendor_message_id} sub:001 dlvrd:{'001' if m.stat == 'DELIVRD' else '000'} "
                                 f"submit date:{m.submitted_at:%y%m%d%H%M} done date:{done:%y%m%d%H%M} "
                                 f"stat:{m.stat} err:{m.err} text:{body[:20]}")
            delivered_only = c["charge"] == Customer.DELIVERED
            m.charged = m.sell_rate if (not delivered_only or m.status in (M.DELIVERED, M.SUBMITTED)) else D(0)
            if m.status in M.FINAL:
                m.dlr_state, m.dlr_code = M.DLR_SENT, "smpp:0x00"
                m.dlr_attempts, m.dlr_last_attempt = 1, (m.done_at or at) + timedelta(milliseconds=rnd.randint(20, 300))
            rows.append(m)
        _bulk(M, rows)
        return len(rows)

    # ------------------------------------------------------------------ binds, money, documents
    def binds(self):
        """Connection history for every bind this adds (kept 90 days, like the real one), and today's state:
        most binds up, a couple down. Note: our SMPP server and router reset these flags when they restart,
        because nobody really connects to a test copy; run this again to put them back."""
        rnd = self.rnd
        cutoff = self.now - timedelta(days=min(self.days, 90))
        sup_users = list(SmppUser.objects.filter(username__startswith="tv"))
        vbinds = [v["bind"] for v in self.vendors]
        down_now = {vbinds[-1].pk} if vbinds else set()
        down_users = {u.pk for u in sup_users if u.username.startswith("tvsmarlowe")}
        if not BindEvent.objects.filter(account__tags=TAG).exists():
            rows = []
            for kind, objs in (("smpp_user", sup_users), ("vendor_bind", vbinds)):
                for o in objs:
                    label = (f"{o.title} ({o.username})" if kind == "smpp_user" else f"{o.title} ({o.host}:{o.port})")[:200]
                    ip = (o.ip.split(",")[0] if kind == "smpp_user" else o.host) or ""
                    t = cutoff + timedelta(hours=rnd.uniform(0, 6))
                    rows.append(BindEvent(at=t, account_id=o.account_id, kind=kind, bind_id=o.pk, label=label,
                                          event="up", reason="Bound.", ip=ip))
                    while True:
                        t += timedelta(days=rnd.expovariate(1 / 6))
                        if t > self.now - timedelta(hours=2):
                            break
                        if kind == "smpp_user":
                            why, code = rnd.choice([
                                ("They stopped answering enquire_link, so we closed the connection.", "net:timeout"),
                                ("They closed the connection (unbind).", ""),
                                ("Connection reset by their side.", "net:disconnect")])
                        else:
                            why, code = rnd.choice([
                                ("No answer from the vendor in time (TimeoutError). Their SMSC or the network may be down.", "net:timeout"),
                                ("The connection closed (ConnectionResetError). The vendor or the network dropped it.", "net:disconnect"),
                                ("The vendor's server refused the connection (ConnectionRefusedError). Wrong port, or their SMSC is down.", "net:refused")])
                        rows.append(BindEvent(at=t, account_id=o.account_id, kind=kind, bind_id=o.pk, label=label,
                                              event="down", reason=why, ip=ip, code=code))
                        if kind == "smpp_user" and rnd.random() < 0.3:
                            for k in range(rnd.randint(1, 4)):
                                rows.append(BindEvent(at=t + timedelta(minutes=2 + k * 11), account_id=o.account_id,
                                                      kind=kind, bind_id=o.pk, label=label, event="refused", ip=ip,
                                                      reason="Login refused: wrong password", code="smpp:0x0E"))
                        t += timedelta(minutes=rnd.choice([0.2, 1, 3, 12, 45, 180]))
                        rows.append(BindEvent(at=t, account_id=o.account_id, kind=kind, bind_id=o.pk, label=label,
                                              event="up", reason="Bound.", ip=ip))
                    if o.pk in (down_users if kind == "smpp_user" else down_now):
                        rows.append(BindEvent(at=self.now - timedelta(minutes=rnd.randint(20, 90)), account_id=o.account_id,
                                              kind=kind, bind_id=o.pk, label=label, event="down", ip=ip, code="net:timeout",
                                              reason="No answer in time. Their system may be slow or down."))
            _bulk(BindEvent, rows)
            self.log(f"  {len(rows):,} bind history rows")
        stamp = self.now
        SmppUser.objects.filter(pk__in=[u.pk for u in sup_users]).exclude(pk__in=down_users).update(
            bound=True, open_sessions=1, last_status_at=stamp)
        SmppUser.objects.filter(pk__in=down_users).update(bound=False, open_sessions=0, last_status_at=stamp)
        VendorBind.objects.filter(pk__in=[b.pk for b in vbinds]).exclude(pk__in=down_now).update(
            bound=True, last_status_at=stamp, last_error="")
        VendorBind.objects.filter(pk__in=down_now).update(bound=False, last_status_at=stamp,
                                                          last_error="TimeoutError: no answer to bind in 10s")

    def money(self):
        """Outbound SMS usage per day (what the caps read), balances and top-ups."""
        cust_ids = [c["account"].pk for c in self.customers]
        since = (self.now - timedelta(days=self.days + 1)).date()
        CustomerUsage.objects.filter(customer_id__in=cust_ids, day__gte=since).delete()
        rows = (M.objects.filter(customer_id__in=cust_ids, created_at__date__gte=since, test=False)
                .exclude(status=M.REFUSED).values("customer_id", "created_at__date")
                .annotate(n=Count("pk"), spend=Sum("charged")))
        CustomerUsage.objects.bulk_create([CustomerUsage(customer_id=r["customer_id"], day=r["created_at__date"],
                                                         messages=r["n"], spend=r["spend"] or 0) for r in rows])
        for c in self.customers:
            cust = c["customer"]
            spent = M.objects.filter(customer=c["account"]).aggregate(s=Sum("charged"))["s"] or D(0)
            if not LedgerEntry.objects.filter(customer=cust, note__startswith="Top-up (test data)").exists():
                week = max(spent / D(str(max(self.days / 7, 1))), D(50))
                total, t = D(0), self.now - timedelta(days=self.days)
                while t < self.now:
                    amt = (week * D(str(self.rnd.uniform(0.9, 1.4)))).quantize(D("1"))
                    e = LedgerEntry.objects.create(customer=cust, amount=amt, note="Top-up (test data)")
                    LedgerEntry.objects.filter(pk=e.pk).update(at=t)
                    total += amt
                    t += timedelta(days=7)
                cust.balance = total - spent
            else:
                topups = LedgerEntry.objects.filter(customer=cust).aggregate(s=Sum("amount"))["s"] or D(0)
                cust.balance = topups - spent
            Customer.objects.filter(pk=cust.pk).update(balance=cust.balance)

    def documents(self):
        """Invoices (to Suppliers) and statements (to Clients) for each full month in the period:
        older ones sent and paid, last month sent and waiting for payment."""
        from crm import statements as st
        from crm.models import Document
        this_month = self.now.date().replace(day=1)
        months, m = [], (self.now - timedelta(days=self.days)).date().replace(day=1)
        while m < this_month:
            months.append(m)
            m = (m + timedelta(days=32)).replace(day=1)
        n = 0
        for acc in Account.objects.filter(tags=TAG):
            for side in st.sides(acc):
                for first in months:
                    if Document.objects.filter(account=acc, kind=st.kind_for(side), period_start=first).exists():
                        continue
                    doc = st.create_document(acc, st.kind_for(side), first)
                    if not doc.total:
                        continue
                    n += 1
                    sent = timezone.make_aware(datetime.combine((first + timedelta(days=32)).replace(day=1), time(6)))
                    paid = first != months[-1]  # last month's is sent and not paid yet
                    Document.objects.filter(pk=doc.pk).update(
                        sent_at=sent, sent_to=acc.billing_email,
                        paid_on=(sent + timedelta(days=self.rnd.randint(20, 40))).date() if paid else None,
                        paid_note="Bank transfer (test data)" if paid else "")
        self.log(f"  {n} invoices and statements")
