"""Number allocations (womble protocol): seeds, runs, loading, hits and 10k expansions. See models.py."""
from core.csvsafe import safe_xlsx
import random
import re
from collections import Counter, defaultdict
from datetime import timedelta
from decimal import Decimal

from django.db import transaction
from django.utils import timezone

from core.models import Country, log
from core.tenancy import current_id
from inventory import services as inv
from inventory.models import SMS, BillingGroup, BillingGroupRate, Number
from sms.models import Message
from sms.refusals import country_of
from wholesale.models import NetworkPrefix

from .models import WombleHit, WombleNumber, WombleRun, WombleSeed, WombleSettings

BLOCK_DIGITS = 5          # a seed's block is every digit but the last 5: 100,000 numbers
EXPAND_DIGITS = 4         # a hit opens the 10,000 block around it
MAX_SCAN = 300_000        # SMS read per seed search, newest first
MIN_LENGTH = 8            # shorter destinations can't hold a 100k block
DISCLAIMER = ("Every number comes from a different range: we take one number from each block of 1,000 across "
              "the ranges where we see live traffic, because connectivity can differ from block to block. "
              "Please test all of the numbers, not just a sample, so we can see which ranges deliver for you.")


def settings_for_portal():
    s = WombleSettings.objects.first()
    return s or WombleSettings.objects.create()


def block_of(number, digits=BLOCK_DIGITS):
    return number[:-digits] if len(number) >= MIN_LENGTH else ""


def mask(text):
    """Digits become #, so codes and phone numbers never reach a Client file. Whitespace is squeezed."""
    return re.sub(r"\s+", " ", re.sub(r"\d", "#", text or "")).strip()[:160]


def network_of(number, country=None):
    prefixes = [number[:i] for i in range(min(len(number), 15), 0, -1)]
    qs = NetworkPrefix.objects.filter(prefix__in=prefixes)
    if country:
        qs = qs.filter(network__country=country)
    return qs.order_by("-prefix").values_list("network__name", flat=True).first() or ""


def used_blocks():
    """100k blocks any run (not cancelled) already took. Every Client gets different blocks."""
    return set(WombleSeed.objects.exclude(run__status=WombleRun.CANCELLED).values_list("block", flat=True))


def find_seeds(supplier, since, until=None, country=None, limit=None, exclude=None, apps=None):
    """The busiest 100k blocks in what `supplier` sent us between `since` and `until`, busiest first.

    Each seed: block, seed (the block's most-sent-to number), messages, country, network, sids (top two
    sender IDs), all_sids (every sender ID seen there, lower case) and content (up to three distinct templates,
    digits masked). Blocks in `exclude` are left out. With `apps` (lower-case sender IDs), only SMS from
    those apps count.
    """
    until = until or timezone.now()
    qs = (Message.objects.filter(supplier=supplier, received_at__gte=since, received_at__lte=until)
          .order_by("-received_at").values_list("destination", "source", "body")[:MAX_SCAN])
    dial = country.dial_code if country else ""
    count, dests, sids, bodies = Counter(), defaultdict(Counter), defaultdict(Counter), defaultdict(Counter)
    for dest, src, body in qs.iterator(chunk_size=5000):
        dest = inv.normalise(dest)
        b = block_of(dest)
        if not b or (dial and not dest.startswith(dial)):
            continue
        if apps is not None and (src or "").lower() not in apps:
            continue
        count[b] += 1
        dests[b][dest] += 1
        if src:
            sids[b][src] += 1
        if body:
            bodies[b][mask(body)] += 1
    exclude = exclude or set()
    out = []
    countries = {}
    for b, n in count.most_common():
        if b in exclude:
            continue
        seed = dests[b].most_common(1)[0][0]
        iso = country_of(seed)
        if iso not in countries:
            countries[iso] = Country.objects.filter(iso2=iso).first() if iso else None
        c = countries[iso]
        out.append({"block": b, "seed": seed, "messages": n, "country": c, "network": network_of(seed, c),
                    "sids": ", ".join(s for s, _ in sids[b].most_common(2)),
                    "all_sids": {s.lower() for s in sids[b]},
                    "content": "\n".join(t for t, _ in bodies[b].most_common(3))})
        if limit and len(out) >= limit:
            break
    return out


def _taken(prefix):
    """Numbers starting with `prefix` that the switch (any portal) or an earlier run already holds."""
    # Platform-level lookup of the number column only: a number is unique across the whole switch.
    held = set(Number.unscoped.filter(number__startswith=prefix).values_list("number", flat=True))
    held |= set(WombleNumber.unscoped.filter(number__startswith=prefix, run__status__in=[WombleRun.DRAFT,
                                                                                       WombleRun.LOADED])
                .values_list("number", flat=True))
    return held


def pick_numbers(block, per_block=1000, rng=None):
    """One random free number from every `per_block` numbers inside the 100k `block`."""
    rng = rng or random.SystemRandom()
    width = BLOCK_DIGITS
    size = 10 ** width
    taken = _taken(block)
    out = []
    for start in range(0, size, per_block):
        free = [n for n in (block + str(start + i).zfill(width) for i in range(per_block)) if n not in taken]
        if free:
            out.append(rng.choice(free))
    return out


@transaction.atomic
def build_run(supplier, client, seeds, rate_in, rate_out, currency, since, until, per_block=1000, user=None,
              via="ui", rng=None):
    """Save a draft run for `client` from `seeds` (find_seeds output). Nothing is loaded yet."""
    if not seeds:
        raise ValueError("No seeds to build from. Widen the time window or pick another Supplier.")
    clash = used_blocks() & {s["block"] for s in seeds}
    if clash:
        raise ValueError(f"{len(clash)} of these blocks already went to a Client in another run. Every Client gets "
                         "different blocks, so search the seeds again.")
    run = WombleRun.objects.create(supplier=supplier, client=client, rate_in=rate_in, rate_out=rate_out,
                                   currency=currency, per_block=per_block, traffic_from=since, traffic_to=until,
                                   created_by=user if getattr(user, "is_authenticated", False) else None,
                                   created_via=via)
    rows = []
    for s in seeds:
        seed = WombleSeed.objects.create(run=run, block=s["block"], seed=s["seed"], messages=s["messages"],
                                         country=s["country"], network=s["network"][:80], sids=s["sids"][:200],
                                         content=s["content"], rate_in=s.get("rate_in"))
        rows += [WombleNumber(run=run, seed=seed, number=n) for n in pick_numbers(s["block"], per_block, rng)]
    WombleNumber.objects.bulk_create(rows, batch_size=2000)
    log(user, "womble.build", client, via=via, run=run.pk, seeds=len(seeds), numbers=len(rows))
    return run


def _group_for(run, seed):
    """The billing group a seed's numbers go in: one per seed, under the Supplier."""
    if seed.billing_group_id:
        return seed.billing_group
    if not seed.country:
        raise ValueError(f"Block {seed.block}… has no known country, so it can't get a billing group.")
    title = f"{seed.country.iso2} {seed.network or ''} {seed.block}xxxxx".replace("  ", " ")[:120]
    g, made = BillingGroup.objects.get_or_create(
        supplier=run.supplier, title=title,
        defaults={"country": seed.country, "network": seed.network[:60], "currency": run.currency,
                  "routing_type": BillingGroup.SMS,
                  "note": f"Number allocations: 100k block {seed.block}, seen {seed.messages:,} SMS. "
                          f"Sender IDs: {seed.sids or 'none'}."})
    if made:
        terms = run.client.payment_terms or run.supplier.payment_terms
        if terms is None:
            from core.models import PaymentTerms
            terms = PaymentTerms.objects.order_by("pk").first()
        rate_in = seed.rate_in if seed.rate_in is not None else run.rate_in
        BillingGroupRate.objects.create(billing_group=g, channel=SMS, slot=1, payment_terms=terms,
                                        rate_in=rate_in, rate_out=run.rate_out)
    seed.billing_group = g
    seed.save(update_fields=["billing_group"])
    return g


@transaction.atomic
def load_run(given, user=None, via="ui"):
    """Add the run's numbers to the switch and allocate them to the Client. Returns (allocated, skipped)."""
    run = WombleRun.objects.select_for_update().get(pk=given.pk)
    if run.status != WombleRun.DRAFT:
        raise ValueError("This run isn't a draft any more.")
    allocated = skipped = 0
    for seed in run.seeds.all():
        nums = list(seed.numbers.filter(run=run).values_list("number", flat=True))
        if not nums:
            continue
        group = _group_for(run, seed)
        res = inv.add_numbers(group, nums, user=user, via=via)
        lost = set(res.duplicates) | set(res.taken)
        if lost:
            WombleNumber.objects.filter(run=run, number__in=lost).update(skipped=True)
            skipped += len(lost)
        terms = group.rates.filter(channel=SMS).values_list("payment_terms", flat=True).first()
        from core.models import PaymentTerms
        terms = PaymentTerms.objects.filter(pk=terms).first()
        made, _ = inv.allocate(list(Number.objects.filter(number__in=res.created)), run.client, terms,
                               rates=[dict(slot=1, payment_terms=terms, time_of_day=None, rate_out=run.rate_out)],
                               channels=[SMS], user=user, via=via)
        allocated += made
    run.status, run.loaded_at = WombleRun.LOADED, timezone.now()
    run.loaded_by = user if getattr(user, "is_authenticated", False) else None
    run.save(update_fields=["status", "loaded_at", "loaded_by"])
    given.status, given.loaded_at, given.loaded_by = run.status, run.loaded_at, run.loaded_by
    log(user, "womble.load", run.client, via=via, run=run.pk, allocated=allocated, skipped=skipped)
    return allocated, skipped


def cancel_run(run, user=None, via="ui"):
    if run.status != WombleRun.DRAFT:
        raise ValueError("Only a draft can be cancelled. Loaded numbers are changed on the Numbers page.")
    run.status = WombleRun.CANCELLED
    run.save(update_fields=["status"])
    log(user, "womble.cancel", run.client, via=via, run=run.pk)


# --- Hits and 10k expansions ------------------------------------------------------------------

def check_hits(now=None, expand=None):
    """Record new hits in the current portal and, with "Expand on a hit" on, open each hit's 10k block.
    Returns (hits recorded, expansion runs loaded)."""
    now = now or timezone.now()
    st = settings_for_portal()
    # Look back a little past the last check: an SMS saved a moment late still counts (hits never double:
    # one per message).
    since = (st.hits_checked_until - timedelta(minutes=15)) if st.hits_checked_until else (now - timedelta(days=2))
    expand = st.auto_expand if expand is None else expand
    live = WombleNumber.objects.filter(run__status=WombleRun.LOADED, skipped=False)
    if not live.exists():
        st.hits_checked_until = now
        st.save(update_fields=["hits_checked_until"])
        return 0, 0
    by_number = {}
    for wn in live.select_related("run"):
        by_number.setdefault(wn.number, wn)
    msgs = (Message.objects.filter(received_at__gt=since, received_at__lte=now, status=Message.FORWARDED,
                                   destination__in=list(by_number))
            .exclude(pk__in=WombleHit.objects.values("message_id")).order_by("received_at"))
    hits = expansions = 0
    for m in msgs:
        wn = by_number.get(inv.normalise(m.destination))
        if not wn or m.supplier_id != wn.run.supplier_id or m.client_id != wn.run.client_id:
            continue
        hit = WombleHit.objects.create(number=wn, message=m, at=m.received_at, sender=(m.source or "")[:32])
        hits += 1
        log(None, "womble.hit", wn.run.client, via="womble", number=wn.number, run=wn.run_id)
        if expand and expand_hit(hit):
            expansions += 1
    st.hits_checked_until = now
    st.save(update_fields=["hits_checked_until"])
    return hits, expansions


def expanded_blocks(client):
    return set(WombleRun.objects.filter(kind=WombleRun.EXPAND, client=client)
               .exclude(status=WombleRun.CANCELLED)
               .values_list("note", flat=True))


@transaction.atomic
def expand_hit(hit):
    """Allocate the 10,000 block around a hit to the same Client at the same rates. Returns the run, or None
    when that Client already has this block opened."""
    wn = hit.number
    run = wn.run
    block10k = wn.number[:-EXPAND_DIGITS]
    key = f"10k block {block10k}xxxx"
    if key in expanded_blocks(run.client):
        return None
    taken = _taken(block10k)
    nums = [n for n in (block10k + str(i).zfill(EXPAND_DIGITS) for i in range(10 ** EXPAND_DIGITS)) if n not in taken]
    exp = WombleRun.objects.create(kind=WombleRun.EXPAND, supplier=run.supplier, client=run.client,
                                   currency=run.currency, rate_in=run.rate_in, rate_out=run.rate_out, per_block=1,
                                   traffic_from=hit.at, traffic_to=hit.at, hit=hit, created_via="womble", note=key)
    seed = wn.seed
    new_seed = WombleSeed.objects.create(run=exp, block=seed.block if seed else block_of(wn.number),
                                         seed=wn.number, messages=1, country=seed.country if seed else None,
                                         network=seed.network if seed else "", sids=hit.sender,
                                         content=seed.content if seed else "",
                                         billing_group=seed.billing_group if seed else None)
    WombleNumber.objects.bulk_create([WombleNumber(run=exp, seed=new_seed, number=n) for n in nums], batch_size=2000)
    allocated, _ = load_run(exp, via="womble")
    log(None, "womble.expand", run.client, via="womble", block=block10k, allocated=allocated, hit=wn.number)
    return exp


# --- The daily run ------------------------------------------------------------------------------

def card_rate_in(supplier, seed):
    """(rate, currency code) the Supplier pays us for this seed's country/network, from its rate card."""
    from inventory import ratecards
    if not seed.get("country"):
        return None
    return ratecards.price(supplier.pk, "in", seed["country"].pk, seed["seed"])


def busy_apps(supplier, since, until, minimum):
    """{app (lower case): SMS count} for sender IDs the Supplier sent MORE than `minimum` times."""
    from django.db.models import Count
    from django.db.models.functions import Lower
    rows = (Message.objects.filter(supplier=supplier, received_at__gte=since, received_at__lte=until)
            .exclude(source="").annotate(app=Lower("source")).values("app").annotate(n=Count("pk")))
    return {r["app"]: r["n"] for r in rows if r["n"] > minimum}


def _currency(code, client):
    from core.models import Currency, portal_default_currency
    return (Currency.objects.filter(code=code).first() if code else None) or client.currency or portal_default_currency()


def daily_due(now=None):
    now = now or timezone.now()
    st = settings_for_portal()
    return (st.daily and st.daily_supplier_id and st.last_daily != now.date() and now.hour >= st.daily_hour), st


def daily_run(now=None, force=False, rng=None):
    """Build, load and allocate today's ranges for every listed Client. Returns (runs, notes).

    Same protocol as by hand: the Supplier's last 24 hours, apps seen more than `min_sid_count` times, their
    busiest 100k blocks, one number per 1,000, every Client different blocks. Ranges with a Client's
    preferred apps go to that Client first."""
    from .models import WombleClient
    now = now or timezone.now()
    due, st = daily_due(now)
    if not (due or (force and st.daily_supplier_id)):
        return [], []
    sup = st.daily_supplier
    since = now - timedelta(hours=24)
    st.last_daily = now.date()
    st.save(update_fields=["last_daily"])
    notes = []
    apps = busy_apps(sup, since, now, st.min_sid_count)
    clients = list(WombleClient.objects.filter(active=True).select_related("client", "client__currency"))
    if not clients:
        notes.append("No Clients are listed for the daily run.")
        return [], notes
    if not apps:
        notes.append(f"No app was seen more than {st.min_sid_count} times from {sup} in the last 24 hours.")
        return [], notes
    pool = find_seeds(sup, since, now, exclude=used_blocks(), apps=set(apps))
    # Clients with preferred apps choose first, so a Client that asked for TikTok gets the TikTok ranges.
    clients.sort(key=lambda c: (not c.app_list(), c.client.title.lower()))
    runs = []
    for wc in clients:
        want = set(wc.app_list())
        mine = [s for s in pool if want & s["all_sids"]] if want else []
        rest = [s for s in pool if s not in mine]
        chosen = (mine + rest)[:st.seeds_per_client]
        if not chosen:
            notes.append(f"No new ranges left for {wc.client}: every busy block already went to a Client.")
            continue
        pool = [s for s in pool if s not in chosen]
        code = None
        for s in chosen:
            found = card_rate_in(sup, s)
            if found:
                s["rate_in"], code = found[0], code or found[1]
        rate_in = next((s["rate_in"] for s in chosen if s.get("rate_in") is not None), Decimal("0"))
        run = build_run(sup, wc.client, chosen, rate_in, wc.rate_out, _currency(code, wc.client), since, now,
                        via="daily", rng=rng)
        run.note = "Daily run. Apps: " + ", ".join(sorted({a for s in chosen for a in s["all_sids"] if a in apps}))[:250]
        run.save(update_fields=["note"])
        load_run(run, via="daily")
        runs.append(run)
        if len(chosen) < st.seeds_per_client:
            notes.append(f"{wc.client} got {len(chosen)} of {st.seeds_per_client} ranges: no more busy blocks today.")
    log(None, "womble.daily", sup, via="daily", runs=len(runs), apps=len(apps))
    return runs, notes


def mark_emailed(run, note="", user=None, via="ui"):
    run.emailed_at = timezone.now()
    run.emailed_note = note[:200]
    run.save(update_fields=["emailed_at", "emailed_note"])
    log(user, "womble.emailed", run.client, via=via, run=run.pk, note=note[:200])


# --- The Client file --------------------------------------------------------------------------

def client_rows(run):
    """Rows for the Client: Number, Destination country, Network, SID, Content. No seed or block columns."""
    out = []
    for wn in (run.numbers.filter(skipped=False).select_related("seed", "seed__country").order_by("seed_id", "number")):
        s = wn.seed
        out.append([wn.number, str(s.country) if s and s.country else "", s.network if s else "",
                    s.sids if s else "", (s.content if s else "").replace("\n", " | ")])
    return out


def client_file(run):
    """The Excel for the Client: their numbers, then one row per range, then the note to test them all."""
    import io

    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill

    wb = Workbook()
    ws = wb.active
    ws.title = "Numbers"
    head = ["Number", "Destination country", "Network", "SID", "Content"]
    ws.append(head)
    for row in client_rows(run):
        ws.append(row)
    ranges = wb.create_sheet("Ranges")
    ranges.append(["Destination country", "Network", "SID", "Content", "Numbers"])
    for s in run.seeds.select_related("country"):
        n = s.numbers.filter(skipped=False).count()
        ranges.append([str(s.country or ""), s.network, s.sids, s.content.replace("\n", " | "), n])
    ranges.append([])
    ranges.append(["Please note: " + DISCLAIMER])
    fill = PatternFill("solid", fgColor="1F3A5F")
    for sheet in (ws, ranges):
        for c in sheet[1]:
            c.font, c.fill = Font(bold=True, color="FFFFFF"), fill
        sheet.freeze_panes = "A2"
        for col, width in zip("ABCDE", (16, 22, 22, 24, 70)):
            sheet.column_dimensions[col].width = width
    for row in ws.iter_rows(min_row=2, max_col=1):
        row[0].number_format = "@"
        row[0].alignment = Alignment(horizontal="left")
    buf = io.BytesIO()
    safe_xlsx(wb).save(buf)
    return buf.getvalue()


def file_name(run):
    countries = sorted({str(s.country) for s in run.seeds.select_related("country") if s.country})
    where = countries[0] if len(countries) == 1 else "Test"
    return f"Konekta - {where} numbers ({run.client.title}) - {run.created_at:%Y-%m-%d}.xlsx"


def email_text(run):
    n = run.numbers.filter(skipped=False).count()
    where = ", ".join(sorted({str(s.country) for s in run.seeds.select_related("country") if s.country})) or "test"
    nets = ", ".join(sorted({s.network for s in run.seeds.all() if s.network}))
    sids = Counter()
    for s in run.seeds.all():
        for x in filter(None, (p.strip() for p in s.sids.split(","))):
            sids[x] += 1
    top = ", ".join(s for s, _ in sids.most_common(3))
    rate = f"{run.currency.code} {run.rate_out.normalize():f}" if isinstance(run.rate_out, Decimal) else run.rate_out
    lines = [f"Subject: {where} numbers – {timezone.localdate():%d %b %Y}", "", "Hi,",
             f"Please find attached {n:,} {where}{f' ({nets})' if nets else ''} numbers, allocated to you and live on "
             f"your bind now. Rate: {rate} per SMS.", "",
             "Please note: " + DISCLAIMER]
    if top:
        lines.append(f"Traffic is mainly {top}.")
    lines += ["", "Kind regards,", "Jaden"]
    return "\n".join(lines)


def summary(run):
    total = run.numbers.count()
    skipped = run.numbers.filter(skipped=True).count()
    return {"id": run.pk, "kind": run.get_kind_display(), "status": run.get_status_display(),
            "supplier": str(run.supplier), "client": str(run.client), "currency": run.currency.code,
            "money_in": str(run.rate_in), "money_out": str(run.rate_out), "seeds": run.seeds.count(),
            "numbers": total - skipped, "skipped": skipped,
            "hits": WombleHit.objects.filter(number__run=run).count(),
            "created": run.created_at, "loaded": run.loaded_at, "note": run.note}


def portal_id():
    return current_id()


# --- Background tick (run by the alert checker every 5 minutes) -------------------------------

def tick(now=None):
    """Every portal that uses Number allocations: record hits (and expand), then the daily run when due.
    One portal failing never stops the others. Returns {portal id: (hits, expansions, daily runs)}."""
    import logging

    from core.tenancy import use_tenant
    now = now or timezone.now()
    # Platform-level list of portals that have Number allocations set up or loaded runs; each one is then
    # handled inside its own portal.
    tids = set(WombleSettings.unscoped.values_list("tenant_id", flat=True))
    tids |= set(WombleRun.unscoped.filter(status=WombleRun.LOADED).values_list("tenant_id", flat=True))
    out = {}
    for tid in sorted(tids):
        try:
            with use_tenant(tid):
                hits, exp = check_hits(now)
                runs, _ = daily_run(now)
                out[tid] = (hits, exp, len(runs))
        except Exception:  # noqa: BLE001 - keep going for the other portals
            logging.getLogger("womble").exception("Number allocations failed for portal %s", tid)
    return out


def adopt(supplier, user=None, via="adopt"):
    """Record numbers loaded by hand before this page existed (e.g. Mozambique, 19 Dec 2026) as loaded runs, one
    per Client, so their ranges count as used and their hits are tracked and expanded. Numbers already in a run
    are left alone. Returns {client: numbers adopted}."""
    from inventory.models import Allocation
    known = set(WombleNumber.objects.exclude(run__status=WombleRun.CANCELLED).values_list("number", flat=True))
    allocs = (Allocation.objects.filter(ends_at__isnull=True, channel=SMS, number__billing_group__supplier=supplier)
              .select_related("client", "number__billing_group__country", "number__billing_group__currency")
              .prefetch_related("rates"))
    by_client = defaultdict(list)
    for a in allocs:
        if a.number.number not in known:
            by_client[a.client].append(a)
    out = {}
    now = timezone.now()
    for client, rows in by_client.items():
        first = rows[0]
        g = first.number.billing_group
        rate_out = next((r.rate_out for r in first.rates.all()), Decimal("0"))
        rate_in = g.rates.filter(channel=SMS).values_list("rate_in", flat=True).first() or Decimal("0")
        run = WombleRun.objects.create(supplier=supplier, client=client, currency=g.currency, rate_in=rate_in,
                                       rate_out=rate_out, traffic_from=now, traffic_to=now, status=WombleRun.LOADED,
                                       loaded_at=now, created_via=via, note="Loaded by hand before this page existed.")
        seeds = {}
        nums = []
        for a in rows:
            n = a.number.number
            b = block_of(n)
            if b not in seeds:
                bg = a.number.billing_group
                seeds[b] = WombleSeed.objects.create(run=run, block=b, seed=n, country=bg.country,
                                                     network=bg.network, billing_group=bg)
            nums.append(WombleNumber(run=run, seed=seeds[b], number=n))
        WombleNumber.objects.bulk_create(nums, batch_size=2000)
        out[client] = len(nums)
        log(user, "womble.adopt", client, via=via, run=run.pk, numbers=len(nums))
    return out
