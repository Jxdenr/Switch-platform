"""The Rate card tab on a Supplier's or Client's account: see the prices in use, edit a new version,
upload a card, register a full-stream country, and download the card to send them."""
from datetime import datetime, time as dtime

from django.contrib import messages
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from core.access import require_any
from core.models import Country, log
from crm.models import Account
from wholesale.models import Network
from . import ratecards as rc
from .models import RateCard, RateCardLine


def _side(request, acc):
    sides = rc.sides(acc)
    if not sides:
        return None
    s = request.GET.get("side") or request.POST.get("side")
    return s if s in sides else sides[0]


def _channel(request):
    c = request.GET.get("ch") or request.POST.get("ch")
    return c if c in (rc.SMS, rc.VOICE) else rc.SMS


WORDS = {  # what the page says for each kind of card
    rc.SMS: {"unit": "SMS", "what": "SMS", "what_plural": "SMS", "what_cap_plural": "SMS", "example": "0.03"},
    rc.VOICE: {"unit": "minute", "what": "call", "what_plural": "calls", "what_cap_plural": "Calls", "example": "0.012"},
}


def _start(text):
    """A start date from the form: today (or blank) means now; a later day means the start of that day in
    the portal's time zone."""
    if not text:
        return timezone.now()
    day = datetime.strptime(text, "%Y-%m-%d").date()
    if day <= timezone.localdate():
        return timezone.now()
    return timezone.make_aware(datetime.combine(day, dtime.min))


def _network(text, country):
    t = "".join(ch for ch in (text or "") if ch.isdigit())
    if not t:
        return None
    if len(t) == 3:  # a bare MCC means the whole country
        return None
    net = Network.objects.filter(mcc=t[:3], mnc__in={t[3:], t[3:].zfill(2), t[3:].zfill(3)}).first()
    if not net:
        raise ValueError(f"Network {t[:3]}-{t[3:]} isn't on the shared network list.")
    if net.country_id != country.pk:
        raise ValueError(f"{net} is in {net.country}, not {country}.")
    return net


def _rate(text, ch=None):
    v = rc.parse_rate(text)
    if v is None:
        w = WORDS[ch or rc.SMS]
        raise ValueError(f"Type the price per {w['unit']}, e.g. {w['example']}.")
    return v


def _filename(card, ext):
    v = f"v{card.version}" if card.version else "draft"
    side = "" if len(rc.sides(card.account)) < 2 else f" {card.side_word}"
    kind = "Voice" if card.channel == rc.VOICE else "SMS"
    return f"{card.account} {kind} rate card{side} {v}.{ext}".replace("/", "-")


def _history(acc, side, current, ch=rc.SMS):
    now = timezone.now()
    out = []
    for c in (RateCard.objects.filter(account=acc, side=side, channel=ch, status__in=[RateCard.PUBLISHED, RateCard.CANCELLED])
              .select_related("created_by").order_by("-version")):
        if c.status == RateCard.CANCELLED:
            c.state, c.tone = "Cancelled", "free"
        elif current and c.pk == current.pk:
            c.state, c.tone = "In use now", "ok"
        elif c.effective_from > now:
            c.state, c.tone = "Starts " + timezone.localtime(c.effective_from).strftime("%d %b %Y"), "warn"
        else:
            c.state, c.tone = "Replaced", "free"
        c.n = rc.counts(c)
        c.can_cancel = c.status == RateCard.PUBLISHED and c.effective_from > now
        out.append(c)
    return out


@require_any("customers", "money")
def rate_card(request, pk):
    acc = get_object_or_404(Account, pk=pk)
    side, ch = _side(request, acc), _channel(request)
    if request.method == "POST" and side:
        return _post(request, acc, side, ch)
    ctx = {"acc": acc, "tab": "ratecard", "nav": acc.nav_key, "side": side, "sides": rc.sides(acc), "ch": ch,
           "countries": Country.objects.order_by("name"), "today": timezone.localdate(), **WORDS[ch]}
    ctx.update({
        "money_label": "Money in" if side == rc.IN else "Money out",
        "in_use_tip": f"The latest published card whose start date has come, used to price {WORDS[ch]['what_plural']} now.",
        "full_stream_tip": (f"Use this when a Supplier sends us a whole country's {WORDS[ch]['what_plural']} "
                            "(for example all of Egypt). Register the country and agreed price before traffic starts, "
                            f"so every {WORDS[ch]['what']} on our numbers is priced from the first one."),
        "full_stream_price_tip": (f"The price agreed with them for each {WORDS[ch]['unit']} on our numbers, "
                                  f"e.g. {WORDS[ch]['example']}."),
        "draft_price_tip": f"The new price per {WORDS[ch]['unit']}. Change it here and press Save changes.",
    })
    if side:
        draft = rc.draft_for(acc, side, create=False, channel=ch)
        if draft:
            rc.refresh(draft)
        current = rc.in_use(acc, side, channel=ch)
        ctx.update({
            "current": current, "upcoming": rc.upcoming(acc, side, channel=ch), "draft": draft,
            "current_rows": rc.export_rows(current) if current else [],
            "draft_lines": draft.lines.select_related("country", "network") if draft else [],
            "draft_counts": rc.counts(draft) if draft else None,
            "draft_warnings": rc.warnings(draft, timezone.now()) if draft else [],
            "history": _history(acc, side, current, ch),
            "full_streams": [r for r in (rc.export_rows(current) if current else []) if r["full_stream"]],
            "currency": (draft or current).currency if (draft or current) else rc.default_currency(acc),
        })
    return render(request, "inventory/rate_card.html", ctx)


def _post(request, acc, side, ch=rc.SMS):
    a = request.POST.get("action")
    url = f"/accounts/{acc.pk}/rate-card/?side={side}&ch={ch}"
    w = WORDS[ch]
    try:
        if a == "start":
            rc.draft_for(acc, side, request.user, channel=ch)
            messages.success(request, "New version started from the prices agreed now. Change what you need, then publish it.")
        elif a == "save":
            card = rc.draft_for(acc, side, request.user, channel=ch)
            changed = 0
            for line in card.lines.all():
                raw = request.POST.get(f"rate_{line.pk}")
                remove = request.POST.get(f"remove_{line.pk}")
                fs = bool(request.POST.get(f"fs_{line.pk}"))
                new = None if remove else (rc.parse_rate(raw) if raw not in (None, "") else line.rate)
                if new != line.rate or fs != line.full_stream:
                    rc.set_line(card, line.country, line.network, new, full_stream=fs)
                    changed += 1
            messages.success(request, f"Saved {changed} change{'s' if changed != 1 else ''} to the draft.")
        elif a == "add":
            card = rc.draft_for(acc, side, request.user, channel=ch)
            country = get_object_or_404(Country, pk=request.POST.get("country"))
            net = _network(request.POST.get("mccmnc"), country)
            rc.set_line(card, country, net, _rate(request.POST.get("rate"), ch),
                        full_stream=bool(request.POST.get("full_stream")) and side == rc.IN)
            messages.success(request, f"Added {net or country} to the draft.")
        elif a == "currency":
            card = rc.draft_for(acc, side, request.user, channel=ch)
            code = (request.POST.get("currency") or "").strip().upper()[:3]
            if len(code) == 3:
                card.currency = code
                card.save(update_fields=["currency"])
        elif a == "upload" and request.FILES.get("file"):
            from imports import reader
            card = rc.draft_for(acc, side, request.user, channel=ch)
            try:
                sheets = reader.read(request.FILES["file"])
            except reader.FileProblem as e:
                raise ValueError(str(e))
            rows, problems = rc.read_rows(sheets, currency=card.currency, owner=str(acc))
            if rows:
                n, removed = rc.merge(card, rows, whole_card=bool(request.POST.get("whole_card")))
                messages.success(request, f"Read {n} price{'s' if n != 1 else ''} into the draft"
                                 + (f" and removed {removed} not in the file" if removed else "")
                                 + ". Check the changes below, then publish.")
            for p in problems[:15]:
                messages.error(request, p)
            if len(problems) > 15:
                messages.error(request, f"…and {len(problems) - 15} more rows we couldn't read.")
        elif a == "publish":
            card = rc.draft_for(acc, side, create=False, channel=ch)
            if not card:
                raise ValueError("There's no draft to publish.")
            if not card.lines.exclude(change=RateCardLine.REMOVED).exists() and not rc.latest(acc, side, ch):
                raise ValueError("Add at least one price first.")
            start = _start(request.POST.get("effective_from"))
            rc.publish(card, start, request.user, note=request.POST.get("note", "")[:300])
            log(request.user, "ratecard.publish", acc, side=side, channel=ch, version=card.version,
                effective_from=start.isoformat())
            when = "now" if start <= timezone.now() else f"on {timezone.localtime(start):%d %b %Y}"
            messages.success(request, f"Published version {card.version}. It's used {when}. Download it below to send "
                                      f"to {acc} to confirm.")
        elif a == "discard":
            card = rc.draft_for(acc, side, create=False, channel=ch)
            if card:
                card.delete()
            messages.success(request, "Draft thrown away. The prices in use haven't changed.")
        elif a == "full_stream" and side == rc.IN:
            country = get_object_or_404(Country, pk=request.POST.get("country"))
            rate = _rate(request.POST.get("rate"), ch)
            start = _start(request.POST.get("effective_from"))
            card = rc.add_full_stream(acc, country, rate, start, request.user, channel=ch)
            log(request.user, "ratecard.full_stream", acc, country=country.name, rate=str(rate), version=card.version,
                channel=ch)
            messages.success(request, f"{country} registered as a full stream at {rate} {card.currency} per "
                                      f"{w['unit']} (version {card.version}). {w['what_cap_plural']} on our "
                                      f"{country} numbers are priced at this rate unless their billing group has its "
                                      "own; the rest go back with this Supplier's send-back code.")
        elif a in ("cancel", "confirm"):
            card = get_object_or_404(RateCard, pk=request.POST.get("card"), account=acc)
            if a == "cancel":
                if rc.cancel(card):
                    messages.success(request, f"Version {card.version} cancelled. It will never be used.")
                else:
                    messages.error(request, "Only a version that hasn't started yet can be cancelled. To change "
                                            "prices in use, start a new version.")
            else:
                card.confirmed_at = timezone.now()
                card.confirmed_note = request.POST.get("confirmed_note", "")[:200]
                card.save(update_fields=["confirmed_at", "confirmed_note"])
                messages.success(request, f"Version {card.version} marked as confirmed by {acc}.")
    except ValueError as e:
        messages.error(request, f"Not saved. {e}")
    return redirect(url)


@require_any("customers", "money")
def rate_card_download(request, pk, card_pk, fmt):
    acc = get_object_or_404(Account, pk=pk)
    card = get_object_or_404(RateCard, pk=card_pk, account=acc)
    if fmt == "xlsx":
        body, ctype = rc.to_xlsx(card), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    elif fmt == "csv":
        body, ctype = rc.to_csv(card), "text/csv"
    elif fmt == "pdf":
        from core.tenancy import current_id
        from core.models import Tenant
        t = Tenant.objects.filter(pk=current_id()).first()
        body, ctype = rc.to_pdf(card, company=(t.company_name or t.name) if t else ""), "application/pdf"
    else:
        raise Http404
    if card.status == RateCard.PUBLISHED:
        RateCard.objects.filter(pk=card.pk).update(sent_at=timezone.now())
    resp = HttpResponse(body, content_type=ctype)
    resp["Content-Disposition"] = f'attachment; filename="{_filename(card, fmt)}"'
    return resp


@require_any("customers", "money")
def rate_card_blank(request, pk):
    """The blank card in the usual layout, to send a carrier to fill in."""
    acc = get_object_or_404(Account, pk=pk)
    ch = _channel(request)
    card = RateCard(account=acc, side=_side(request, acc) or rc.IN, channel=ch, currency=rc.default_currency(acc))
    resp = HttpResponse(rc.to_xlsx(card, blank=True),
                        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    kind = "Voice" if ch == rc.VOICE else "SMS"
    resp["Content-Disposition"] = f'attachment; filename="{acc} {kind} rate card (blank).xlsx"'.replace("/", "-")
    return resp
