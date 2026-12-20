"""What the Number allocations agent knows about the traffic (Jaden, 20 Dec 2026).

One read of the SMS records for a window answers: what came in (per Supplier, accepted or sent back), what went
out (per Client), which destinations and 100k ranges are busiest, which apps (sender IDs) appear most, which
destination + app pairs are strong, which ranges are new since the window before, and how the ranges already
given to Clients are doing (SMS into them, how many the Client took).

Everything is counted in Python from one pass over the records (newest first, capped at MAX_SCAN), so it costs
two queries for the window and the one before it, plus a few small lookups.
"""
import re
from collections import Counter, defaultdict
from datetime import timedelta

from django.utils import timezone

from crm.models import Account
from inventory import services as inv
from sms.models import Message
from sms.refusals import country_of
from wholesale.models import NetworkPrefix

from .models import WombleNumber, WombleRun, WombleSeed
from .services import block_of, mask

MAX_SCAN = 300_000
NO_APP = "(no sender ID)"
MIN_PAIR = 5          # a pair needs this many SMS before it is called anything but Thin
STRONG_PAIR = 10      # ...and this many, spread out and above the app's normal share, to be Strong


class _Places:
    """Country and network of a 100k block, worked out once per block from one number in it."""

    def __init__(self):
        self.blocks, self.prefixes = {}, {}

    def _networks(self, iso):
        if iso not in self.prefixes:
            self.prefixes[iso] = dict(NetworkPrefix.objects.filter(network__country__iso2=iso)
                                      .values_list("prefix", "network__name")) if iso else {}
        return self.prefixes[iso]

    def of(self, block, number):
        if block not in self.blocks:
            iso = country_of(number)
            nets = self._networks(iso)
            net = next((nets[number[:i]] for i in range(min(len(number), 15), 0, -1) if number[:i] in nets), "")
            self.blocks[block] = (iso or "??", net)
        return self.blocks[block]


def _app_key(src):
    return (src or "").strip().lower() or NO_APP


def _change(now, before):
    if not before:
        return None
    return round((now - before) * 100 / before)


def _label(n, prev, lift, app_share, spread, window_days):
    """Strong needs volume, spread, and a real tie: the app goes here more than its normal share (lift), or most
    of the app goes here (in a stream that is nearly all one country, lift stays near 1 for every pair)."""
    if n < MIN_PAIR:
        return "Thin"
    if not prev:
        return "New"
    if n >= STRONG_PAIR and (lift >= 1.2 or app_share >= 0.5) and spread >= (2 if window_days >= 2 else 3):
        return "Strong"
    if n >= prev * 1.5:
        return "Rising"
    if n <= prev * 0.5:
        return "Fading"
    return "Steady"


ACCEPTED_CODES = {"smpp:0x00", "http:200", "http:201", "http:202", ""}


def _kind(status, supplier_code):
    """accepted / sent_back / blocked / failed / waiting for one SMS. Sent back = refused to the Supplier with
    its send-back code, whatever the record's status says."""
    if status == Message.FORWARDED:
        return "accepted"
    if status == Message.NO_ROUTE or (supplier_code or "") not in ACCEPTED_CODES:
        return "sent_back"
    return {Message.BLOCKED: "blocked", Message.FAILED: "failed"}.get(status, "waiting")


KINDS = ("accepted", "sent_back", "blocked", "failed", "waiting")


PHONE_LIKE = re.compile(r"\+?[\d\s-]{7,}")  # short codes (5-6 digits) are apps, not people


def _hide(number):
    """Last 3 digits hidden; a short number is hidden whole."""
    return number[:-3] + "xxx" if len(number) > 6 else "x" * len(number)


def _scan(supplier, since, until, fields):
    qs = Message.objects.filter(received_at__gte=since, received_at__lt=until)
    if supplier is not None:
        qs = qs.filter(supplier=supplier)
    return qs.order_by("-received_at").values_list(*fields)[:MAX_SCAN]


def traffic(supplier=None, since=None, until=None, top=25, private=True):
    """Everything the agent should know about the traffic between `since` and `until` (default: last 24 h).

    `supplier` None means every Supplier. With `private` False, full numbers and SMS text are left out.
    """
    until = until or timezone.now()
    since = since or until - timedelta(hours=24)
    window_days = (until - since).total_seconds() / 86400
    places = _Places()
    spread_unit = (lambda t: t.date()) if window_days >= 2 else (lambda t: (t.date(), t.hour))

    # Numbers already given to Clients: number -> (client id, 100k block).
    given = {n: (c, b) for n, c, b in WombleNumber.objects.filter(run__status=WombleRun.LOADED, skipped=False)
             .values_list("number", "run__client_id", "seed__block")}
    given_blocks = defaultdict(set)
    for b, c in (WombleSeed.objects.exclude(run__status=WombleRun.CANCELLED)
                 .values_list("block", "run__client_id")):
        given_blocks[b].add(c)

    status = Counter()
    by_supplier = defaultdict(Counter)
    by_client = defaultdict(Counter)
    dest_n, dest_blocks = Counter(), defaultdict(set)
    app_n, app_case, app_dests, app_numbers = Counter(), defaultdict(Counter), defaultdict(Counter), defaultdict(set)
    pair_n, pair_spread, pair_numbers, pair_blocks, pair_body = (Counter(), defaultdict(set), defaultdict(set),
                                                                 defaultdict(set), defaultdict(Counter))
    block_n, block_apps, block_numbers, block_status = Counter(), defaultdict(Counter), defaultdict(set), defaultdict(Counter)
    number_n, number_apps = Counter(), defaultdict(Counter)
    hours = Counter()
    alloc_client, alloc_block = defaultdict(Counter), defaultdict(Counter)
    scanned = 0

    fields = ("received_at", "destination", "source", "body", "status", "supplier_code", "supplier_id", "client_id")
    for at, dest, src, body, st, code, sup_id, cli_id in _scan(supplier, since, until, fields).iterator(chunk_size=5000):
        scanned += 1
        st = _kind(st, code)
        status[st] += 1
        by_supplier[sup_id][st] += 1
        if cli_id:
            by_client[cli_id][st] += 1
        hours[at.hour] += 1
        dest = inv.normalise(dest)
        b = block_of(dest)
        if not b:
            continue
        iso, net = places.of(b, dest)
        place = (iso, net)
        app = _app_key(src)
        dest_n[place] += 1
        dest_blocks[place].add(b)
        block_n[b] += 1
        block_apps[b][app] += 1
        block_numbers[b].add(dest)
        block_status[b][st] += 1
        number_n[dest] += 1
        number_apps[dest][app] += 1
        if app != NO_APP:
            app_n[app] += 1
            app_case[app][src.strip()] += 1
            app_dests[app][place] += 1
            app_numbers[app].add(dest)
            key = (place, app)
            pair_n[key] += 1
            pair_spread[key].add(spread_unit(at))
            pair_numbers[key].add(dest)
            pair_blocks[key].add(b)
            if private and body and len(pair_body[key]) < 20:
                pair_body[key][mask(body)] += 1
        if dest in given:
            c, gb = given[dest]
            took = st == "accepted" and cli_id == c
            for bucket in (alloc_client[c], alloc_block[(c, gb or b)]):
                bucket["sms"] += 1
                bucket["accepted" if took else ("sent_back" if st == "sent_back" else "other")] += 1

    # The window before, same length: only counts, for trends and new ranges.
    prev_block, prev_app, prev_pair, prev_total = Counter(), Counter(), Counter(), 0
    for dest, src in _scan(supplier, since - (until - since), since, ("destination", "source")).iterator(chunk_size=5000):
        prev_total += 1
        dest = inv.normalise(dest)
        b = block_of(dest)
        if not b:
            continue
        app = _app_key(src)
        prev_block[b] += 1
        if app != NO_APP:
            prev_app[app] += 1
            prev_pair[(places.of(b, dest), app)] += 1

    names = dict(Account.objects.filter(pk__in=set(by_supplier) | set(by_client) | set(alloc_client)
                                        | {c for cs in given_blocks.values() for c in cs})
                 .values_list("pk", "title"))
    total = sum(status.values())
    with_app = sum(app_n.values()) or 1

    def app_name(a):
        if a == NO_APP:
            return a
        name = app_case[a].most_common(1)[0][0] if app_case[a] else a
        # A sender that is a phone number is a person's number: hidden unless the portal shares numbers.
        return "(phone number)" if not private and PHONE_LIKE.fullmatch(name) else name

    def place_dict(p):
        return {"country": p[0], "network": p[1] or "Unknown network"}

    def split(c):
        n = sum(c.values())
        return {"sms": n, **{k: c[k] for k in KINDS},
                "accepted_pct": round(c["accepted"] * 100 / n, 1) if n else None}

    apps = []
    for a, n in app_n.most_common(top):
        apps.append({"app": app_name(a), "sms": n, "share_pct": round(n * 100 / with_app, 1),
                     "numbers": len(app_numbers[a]), "before": prev_app[a], "change_pct": _change(n, prev_app[a]),
                     "top_destinations": [place_dict(p) | {"sms": c, "share_pct": round(c * 100 / n, 1)}
                                          for p, c in app_dests[a].most_common(3)]})

    pairs = []
    for (place, a), n in pair_n.items():
        if n < 2:
            continue
        base = app_n[a] / with_app
        dest_share = n / dest_n[place]
        lift = round(dest_share / base, 2) if base else 0
        spread = len(pair_spread[(place, a)])
        prev = prev_pair[(place, a)]
        label = _label(n, prev, lift, n / app_n[a], spread, window_days)
        score = n * max(min(lift, 3), n / app_n[a]) * min(spread, 6) / 6
        pairs.append(place_dict(place) | {
            "app": app_name(a), "sms": n, "label": label, "score": round(score, 1),
            "share_of_app_pct": round(n * 100 / app_n[a], 1), "share_of_destination_pct": round(dest_share * 100, 1),
            "lift": lift, "spread": spread, "spread_unit": "days" if window_days >= 2 else "hours",
            "numbers": len(pair_numbers[(place, a)]), "ranges": len(pair_blocks[(place, a)]),
            "before": prev, "change_pct": _change(n, prev),
            "example": pair_body[(place, a)].most_common(1)[0][0] if pair_body[(place, a)] else ""})
    pairs.sort(key=lambda p: (-p["score"], -p["sms"]))

    destinations = [place_dict(p) | {"sms": n, "share_pct": round(n * 100 / (total or 1), 1),
                                     "ranges": len(dest_blocks[p]),
                                     "top_apps": [app_name(a) for a, _ in Counter(
                                         {a: app_dests[a][p] for a in app_dests if app_dests[a][p]}).most_common(3)]}
                    for p, n in dest_n.most_common(top)]

    def range_row(b, n):
        iso, net = places.blocks[b]
        return {"range": b, "country": iso, "network": net or "Unknown network", "sms": n,
                "numbers": len(block_numbers[b]), "apps": [app_name(a) for a, _ in block_apps[b].most_common(3)],
                "accepted": block_status[b]["accepted"], "sent_back": block_status[b]["sent_back"],
                "before": prev_block[b], "new": not prev_block[b],
                "given_to": sorted(names.get(c, "?") for c in given_blocks.get(b, ()))}

    ranges = [range_row(b, n) for b, n in block_n.most_common(top)]
    free = [range_row(b, n) for b, n in block_n.most_common() if b not in given_blocks][:top]
    new = [range_row(b, n) for b, n in block_n.most_common() if not prev_block[b]][:top]

    numbers = [{"number": d if private else _hide(d), "sms": n,
                "apps": [app_name(a) for a, _ in number_apps[d].most_common(3)],
                "given_to": names.get(given[d][0], "?") if d in given else ""}
               for d, n in number_n.most_common(top) if n > 1]

    allocations = {
        "clients": sorted(({"client": names.get(c, "?"), "client_id": c, "accepted": 0, "sent_back": 0, "other": 0, **v,
                            "accepted_pct": round(v["accepted"] * 100 / v["sms"], 1) if v["sms"] else None}
                           for c, v in alloc_client.items()), key=lambda r: -r["sms"]),
        "ranges": sorted(({"client": names.get(c, "?"), "range": b, "accepted": 0, "sent_back": 0, "other": 0, **v,
                           "accepted_pct": round(v["accepted"] * 100 / v["sms"], 1) if v["sms"] else None}
                          for (c, b), v in alloc_block.items()), key=lambda r: (-r["accepted"], -r["sms"]))[:top * 2],
        "numbers_given": len(given),
        "clients_given": Counter(c for c, _ in given.values()),
    }
    allocations["clients_given"] = {names.get(c, str(c)): n for c, n in allocations["clients_given"].items()}

    result = {
        "from": since, "to": until, "supplier": str(supplier) if supplier else "Every Supplier",
        "scanned": scanned, "capped": scanned >= MAX_SCAN,
        "totals": split(status) | {"before": prev_total, "change_pct": _change(total, prev_total)},
        "in_by_supplier": sorted(({"supplier": names.get(s, "Unknown"), **split(c)} for s, c in by_supplier.items()),
                                 key=lambda r: -r["sms"]),
        "out_by_client": sorted(({"client": names.get(c, "?"), **split(v)} for c, v in by_client.items()),
                                key=lambda r: -r["sms"]),
        "destinations": destinations, "apps": apps, "pairs": pairs[:top * 2], "ranges": ranges,
        "new_ranges": new, "free_ranges": free, "numbers": numbers,
        "hours_utc": [hours[h] for h in range(24)], "allocations": allocations,
    }
    result["headlines"] = headlines(result)
    return result


def headlines(r):
    """A few plain sentences: what the agent would say first."""
    out = []
    t = r["totals"]
    if not t["sms"]:
        return ["No SMS came in in this window."]
    line = f"{t['sms']:,} SMS came in"
    if t["change_pct"] is not None:
        line += f" ({'+' if t['change_pct'] >= 0 else ''}{t['change_pct']}% on the window before)"
    out.append(line + f": {t['accepted']:,} accepted by a Client, {t['sent_back']:,} sent back.")
    if r["apps"]:
        a = r["apps"][0]
        d = a["top_destinations"][0] if a["top_destinations"] else None
        out.append(f"Top app: {a['app']} with {a['sms']:,} SMS ({a['share_pct']}% of SMS with a sender ID)"
                   + (f", mostly to {d['country']} {d['network']} ({d['share_pct']}%)." if d else "."))
    strong = [p for p in r["pairs"] if p["label"] in ("Strong", "Rising", "New")][:3]
    if strong:
        out.append("Strongest pairs: " + "; ".join(
            f"{p['app']} to {p['country']} {p['network']} ({p['sms']:,} SMS, {p['label'].lower()})" for p in strong) + ".")
    if r["new_ranges"]:
        out.append(f"{len(r['new_ranges'])} range{'s' if len(r['new_ranges']) != 1 else ''} had traffic now but none "
                   f"in the window before, e.g. {r['new_ranges'][0]['range']}xxxxx "
                   f"({r['new_ranges'][0]['country']} {r['new_ranges'][0]['network']}).")
    if r["free_ranges"]:
        f = r["free_ranges"][0]
        out.append(f"Busiest range not given to any Client yet: {f['range']}xxxxx ({f['country']} {f['network']}, "
                   f"{f['sms']:,} SMS).")
    al = r["allocations"]["clients"]
    if al:
        out.append("Into numbers given to Clients: " + "; ".join(
            f"{c['client']} {c['sms']:,} SMS, {c['accepted']:,} taken" for c in al[:3]) + ".")
    elif r["allocations"]["numbers_given"]:
        out.append(f"No SMS reached any of the {r['allocations']['numbers_given']:,} numbers given to Clients.")
    return out
