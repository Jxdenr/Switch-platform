import csv
import io
import uuid
from datetime import timedelta
from decimal import Decimal, InvalidOperation

from django import forms
from django.conf import settings
from django.contrib import messages
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.db.models import Count, F, Q, Sum
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from core import headfilters
from core.access import portal_view, require
from core.audit import form_changes
from core.models import Country, log
from crm.models import Account, SmppUser
from core.csvstream import csv_download
from core.params import filter_id
from core.periods import rolling
from sms.views import _date_range
from .models import (ApiKey, BuyRate, Customer, LedgerEntry, Network, NetworkPrefix, OutboundMessage as M, Reply,
                     RouteEntry,
                     RoutePlan, SellRate, SmppTestSettings, Vendor, VendorBind, wholesale_currency)
from core.codes import explain
from .quality import by_country, pct, refusal_reasons, top_failures, vendor_quality


def _today():
    now = timezone.localtime()
    return now.replace(hour=0, minute=0, second=0, microsecond=0)


def totals(qs):
    t = qs.aggregate(n=Count("pk"), refused=Count("pk", filter=Q(status=M.REFUSED)),
                     delivered=Count("pk", filter=Q(status=M.DELIVERED)),
                     final=Count("pk", filter=Q(status__in=M.FINAL)),
                     revenue=Sum("charged"), cost=Sum("buy_rate", filter=Q(vendor__isnull=False)))
    t["revenue"], t["cost"] = t["revenue"] or Decimal(0), t["cost"] or Decimal(0)
    t["margin"] = t["revenue"] - t["cost"]
    t["delivered_pct"] = round(100.0 * t["delivered"] / t["final"], 1) if t["final"] else None
    return t


@require("wholesale")
def overview(request):
    since = timezone.now() - timedelta(hours=24)
    live = M.objects.filter(created_at__gte=since, test=False)
    customers = Customer.objects.select_related("account", "route_plan")
    # Counted on their own: joining every message ever sent onto each customer read the whole table (2s+).
    n_today = dict(M.objects.filter(created_at__gte=since).values("customer_id").annotate(n=Count("pk"))
                   .values_list("customer_id", "n"))
    vendors = list(Vendor.objects.select_related("account").annotate(
        n_binds=Count("account__vendor_binds", filter=Q(account__vendor_binds__enabled=True), distinct=True),
        n_up=Count("account__vendor_binds", filter=Q(account__vendor_binds__enabled=True,
                                                    account__vendor_binds__bound=True), distinct=True)))
    # Real delivered % per customer, for the "warn if under" setting
    dq = {r["customer_id"]: r for r in live.values("customer_id").annotate(
        final=Count("pk", filter=Q(status__in=M.FINAL)), ok=Count("pk", filter=Q(status=M.DELIVERED)))}
    customers = list(customers)
    for c in customers:
        c.n_today = n_today.get(c.account_id, 0)
        r = dq.get(c.account_id)
        c.delivered_pct = pct(r["ok"], r["final"]) if r else None
        c.delivery_low = bool(c.delivery_alert_pct and r and r["final"] >= 50
                              and c.delivered_pct < c.delivery_alert_pct)
    # Busiest minute in the last 24 hours (submitted by customers, live)
    from django.db.models.functions import TruncMinute
    peak = (live.exclude(status=M.REFUSED).annotate(m=TruncMinute("created_at")).values("m")
            .annotate(c=Count("pk")).order_by("-c").first())
    q = {r["vendor"].account_id: r for r in vendor_quality(days=1)}
    for v in vendors:
        v.q = q.get(v.account_id)
    return render(request, "wholesale/overview.html", {
        "nav": "ws_overview", "t": totals(live), "customers": customers, "vendors": vendors,
        "currency": wholesale_currency(), "queued": M.objects.filter(status=M.QUEUED).count(),
        "peak_min": peak["c"] if peak else 0, "peak_sec": round(peak["c"] / 60, 1) if peak else 0, "peak_at": peak["m"] if peak else None,
        "waiting": M.objects.filter(status=M.SUBMITTED).count(),
        "dlr_backlog": M.objects.filter(dlr_state__in=[M.DLR_PENDING, M.DLR_FAILED]).count()})


MSG_FILTERS = [("customer", "customer_id"), ("vendor", "vendor_id"), ("status", "status"), ("stat", "stat")]


@require("wholesale")
def message_list(request):
    f = request.GET
    start, end = _date_range(f)
    qs = M.objects.filter(created_at__range=(start, end)).select_related("customer", "vendor", "network", "country")
    for key, field in MSG_FILTERS:
        if f.get(key):
            qs = filter_id(qs, field, f[key]) if field.endswith("_id") else qs.filter(**{field: f[key]})
    if f.get("destination"):
        qs = qs.filter(destination__contains=f["destination"].lstrip("+"))
    if f.get("source"):
        qs = qs.filter(source__icontains=f["source"].strip())
    if f.get("id"):
        qs = qs.filter(Q(message_id=f["id"].strip().lower()) | Q(vendor_message_id=f["id"].strip().lower()))
    if f.get("test") in ("0", "1"):
        qs = qs.filter(test=f["test"] == "1")
    codes = codes_in(qs)
    code = f.get("code", "")
    if code:
        qs = qs.filter(code_q(code))
    if f.get("export") == "csv":
        header = ["Date", "Our ID", "Supplier", "Client", "Client ID", "From", "To", "Network", "Status", "Stat",
                  "Err", "Err meaning", "Network error", "Our answer to supplier", "Client's answer", "Reason",
                  "Sell", "Buy", "Money in", "Test", "Receipt sent", "Supplier's answer to receipt"]
        lbl = lambda k: explain(k).label if k else ""  # noqa: E731
        rows = ([m.created_at.isoformat(), m.message_id, m.customer, m.vendor or "", m.vendor_message_id,
                 m.source, m.destination, m.network or m.country or "", m.get_status_display(), m.stat,
                 m.err, explain(f"err:{m.err}").meaning if m.err else "",
                 lbl(f"neterr:{m.network_error}" if m.network_error else ""), lbl(m.answer_code),
                 lbl(m.vendor_code), m.reason, m.sell_rate, m.buy_rate if m.vendor_id else "", m.charged,
                 "yes" if m.test else "", m.get_dlr_state_display(), lbl(m.dlr_code)]
                for m in qs.select_related("customer", "vendor", "network__country", "country").iterator(chunk_size=5000))
        return csv_download(f"wholesale-{start:%Y%m%d}-{end:%Y%m%d}.csv", header, rows)
    page = Paginator(qs, 100).get_page(f.get("page"))
    return render(request, "wholesale/messages.html", {
        "nav": "ws_messages", "page": page, "t": totals(qs), "currency": wholesale_currency(),
        "date_range": f"{start.astimezone():%Y-%m-%d %H:%M} - {end.astimezone():%Y-%m-%d %H:%M}",
        "f": f, "hb": headfilters.build(request, {
            "date": [("id", "Message ID (ours or the Client's)", "text", None)],
            "customer": [("customer", "Supplier", "list", [(str(a.pk), str(a), "") for a in
                                                            Account.objects.filter(wholesale_customer__isnull=False).order_by("title")])],
            "source": [("source", "Sender contains", "text", None)],
            "destination": [("destination", "Number contains", "text", None)],
            "vendor": [("vendor", "Client", "list", [(str(a.pk), str(a), "") for a in
                                                      Account.objects.filter(wholesale_vendor__isnull=False).order_by("title")])],
            "status": [("status", "Status", "select", [(k, l, "") for k, l in M.STATUSES]),
                       ("code", "Status code", "groups", codes),
                       ("test", "Traffic", "select", [("0", "Live only", "Real traffic sent to phones."),
                                                      ("1", "Test only", "Sent with a test key or login, never sent to a phone.")])],
        }, date_col="date")})


@require("wholesale")
def reply_list(request):
    """Replies handsets sent back on wholesale routes, and which customer each went to."""
    f = request.GET
    start, end = _date_range(f)
    qs = Reply.objects.filter(received_at__range=(start, end)).select_related("customer", "vendor", "original")
    if f.get("customer"):
        qs = filter_id(qs, "customer_id", f["customer"])
    if f.get("vendor"):
        qs = filter_id(qs, "vendor_id", f["vendor"])
    if f.get("state") in dict(Reply.STATES):
        qs = qs.filter(state=f["state"])
    if f.get("source"):
        qs = qs.filter(source__contains=f["source"].lstrip("+"))
    page = Paginator(qs, 100).get_page(f.get("page"))
    return render(request, "wholesale/replies.html", {
        "nav": "ws_replies", "page": page, "n": qs.count(), "f": f, "states": Reply.STATES,
        "date_range": f"{start.astimezone():%Y-%m-%d %H:%M} - {end.astimezone():%Y-%m-%d %H:%M}",
        "customers": Account.objects.filter(wholesale_customer__isnull=False),
        "vendors": Account.objects.filter(wholesale_vendor__isnull=False)})


def code_q(key):
    """Rows where any hop reported this code: our answer, the vendor's answer, or the receipt."""
    fam, _, val = key.partition(":")
    if fam == "stat":
        return Q(stat=val)
    if fam == "err":
        return Q(err=val)
    if fam == "neterr":
        return Q(network_error=val)
    return Q(answer_code=key) | Q(vendor_code=key) | Q(dlr_code=key)


def codes_in(qs):
    """Every code seen in these rows, grouped by hop, for the filter: [(group label, [(key, label)])]."""
    def seen(field, prefix=""):
        keys = qs.exclude(**{field: ""}).values_list(field, flat=True).distinct().order_by(field)[:100]
        return [(prefix + k, explain(prefix + k).label, explain(prefix + k).tip) for k in keys]
    groups = [("Receipt state (stat)", seen("stat", "stat:")), ("Receipt error (err)", seen("err", "err:")),
              ("Network error", seen("network_error", "neterr:")), ("Our answer to the supplier", seen("answer_code")),
              ("Client's answer to us", seen("vendor_code")), ("Supplier's answer to the receipt", seen("dlr_code"))]
    return [(g, opts) for g, opts in groups if opts]


@require("wholesale")
def quality(request):
    per = rolling(request.GET)
    return render(request, "wholesale/quality.html", {"nav": "ws_quality", "per": per,
                                                       "rows": vendor_quality(per.days, now=per.end)})


@require("wholesale", "money")
def profit(request):
    """Where outbound SMS makes and loses money, and a what-if for one supplier and country. Read-only.
    ?partial=whatif returns only the what-if result, so the page can update it in place without a reload."""
    from . import profit as pf
    per = rolling(request.GET)
    days = per.days
    sup, ctry = request.GET.get("supplier", ""), request.GET.get("country", "")
    whatif = pf.options(int(sup), int(ctry), days=days, now=per.end) if sup.isdigit() and ctry.isdigit() else None
    ctx = {"days": days, "per": per, "currency": wholesale_currency(), "whatif": whatif, "sel_supplier": sup, "sel_country": ctry}
    if request.GET.get("partial") == "whatif":
        return render(request, "wholesale/_whatif.html", ctx)
    choices = pf.whatif_choices(max(days, 30), now=per.end)
    picked = next((c for c in choices if str(c["id"]) == sup), None)
    if picked:
        countries = picked["countries"]
    else:  # nothing picked yet: every country any supplier has a rate for (the no-script fallback list)
        seen = {}
        for c in choices:
            for k in c["countries"]:
                seen.setdefault(k["id"], {**k, "per_day": 0})
        countries = sorted(seen.values(), key=lambda k: k["name"])
    return render(request, "wholesale/profit.html", {
        **ctx, "nav": "ws_profit", "d": pf.summary(days, now=per.end, label=per.label if per.custom else None), "choices": choices, "countries": countries})


# ---------- route plans ----------

class PlanForm(forms.ModelForm):
    class Meta:
        model = RoutePlan
        fields = ["title", "mode", "min_delivery_pct", "notes"]
        widgets = {"notes": forms.TextInput(attrs={"placeholder": "Optional, e.g. OTP traffic only"})}
        help_texts = {"title": "A name you'll recognise when giving the plan to a supplier, e.g. \"Premium UK\".",
                      "mode": "How a client is picked for each message. The line under it explains the choice.",
                      "notes": "Optional note for your team."}


class EntryForm(forms.ModelForm):
    class Meta:
        model = RouteEntry
        fields = ["country", "network", "vendor", "priority", "share"]
        help_texts = {"country": "Destination country this client is used for. Blank = every country.",
                      "network": "Optional. Only this network in the country.",
                      "vendor": "The client to send these messages to."}
        widgets = {"priority": forms.NumberInput(attrs={"size": 3, "style": "width:5em"}),
                   "share": forms.NumberInput(attrs={"style": "width:5em", "placeholder": "e.g. 70"})}

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.fields["vendor"].queryset = Account.objects.filter(wholesale_vendor__isnull=False)
        self.fields["country"].empty_label = "All countries"
        self.fields["network"].empty_label = "All networks"
        self.fields["vendor"].empty_label = "Choose a client"


def _entry_words(e):
    return {"Client": str(e.vendor), "Country": str(e.country or "All countries"),
            "Network": str(e.network or "All networks"), "Priority": str(e.priority),
            "Share": f"{e.share}%" if e.share else "(none)"}


@require("wholesale")
def routes(request):
    if request.GET.get("voice") == "1":
        from voice.plans import voice_routes
        return voice_routes(request)
    plan_form = PlanForm(request.POST if request.POST.get("form") == "plan" else None)
    if request.method == "POST":
        if request.POST.get("delete_entry"):
            e = RouteEntry.objects.filter(pk=request.POST["delete_entry"]).select_related(
                "plan", "vendor", "country", "network").first()
            if e:
                log(request.user, "wholesale.route.delete", e.plan, removed=_entry_words(e))
                e.delete()
            return redirect(request.get_full_path())
        if request.POST.get("form") == "plan" and plan_form.is_valid():
            p = plan_form.save()
            log(request.user, "wholesale.plan.add", p)
            messages.success(request, f"Added route plan {p}.")
            return redirect(request.get_full_path())
        if request.POST.get("form") == "entry":
            plan = get_object_or_404(RoutePlan, pk=request.POST.get("plan"))
            ef = EntryForm(request.POST)
            if ef.is_valid():
                e = ef.save(commit=False)
                e.plan = plan
                e.save()
                log(request.user, "wholesale.route.add", plan, added=_entry_words(e))
                messages.success(request, f"Added {e.vendor} to {plan}.")
            else:
                messages.error(request, "Choose a client.")
            return redirect(request.get_full_path())
    plans = list(RoutePlan.objects.prefetch_related("entries__country", "entries__network", "entries__vendor")
                 .annotate(n_customers=Count("customer")))
    for p in plans:
        groups = {}
        for e in p.entries.all():  # shares split traffic within one destination
            groups[(e.country_id, e.network_id)] = groups.get((e.country_id, e.network_id), 0) + (e.share or 0)
        p.split_total = next((t for t in groups.values() if t and t != 100), None)
    return render(request, "wholesale/routes.html", {"nav": "ws_routes", "plans": plans, "plan_form": plan_form,
                                                     "entry_form": EntryForm()})


# ---------- networks ----------

def find_country(v):
    v = (v or "").strip()
    return (Country.objects.filter(Q(name__iexact=v) | Q(iso2__iexact=v)).first()
            or Country.objects.filter(dial_code=v.lstrip("+")).first() if v else None)


@require("wholesale")
def networks(request):
    """Read-only for portals: the list is shared, so only the platform admin imports it (/platform/lists/)."""
    nets = Network.objects.select_related("country").annotate(n_prefixes=Count("prefixes"))
    return render(request, "wholesale/networks.html", {"nav": "ws_networks", "networks": nets})


def import_networks(text):
    """CSV: country, network, mcc, mnc, prefix (one prefix per row, or several separated by spaces)."""
    added, errors = 0, []
    for i, row in enumerate(csv.reader(io.StringIO(text)), 1):
        if len(row) < 5 or not row[2].strip().isdigit():
            if i > 1 or (row and row[0].lower() != "country"):
                errors.append(f"Row {i}: expected country, network, mcc, mnc, prefix")
            continue
        country = find_country(row[0])
        if not country:
            errors.append(f"Row {i}: unknown country {row[0]!r}")
            continue
        net, _ = Network.objects.get_or_create(mcc=row[2].strip(), mnc=row[3].strip().zfill(2),
                                               defaults={"country": country, "name": row[1].strip()})
        for p in row[4].split():
            p = p.strip().lstrip("+")
            if p.isdigit():
                NetworkPrefix.objects.update_or_create(prefix=p, defaults={"network": net})
                added += 1
    return added, errors


# ---------- per account ----------

class CustomerForm(forms.ModelForm):
    class Meta:
        model = Customer
        fields = ["enabled", "route_plan", "charge_on", "credit_mode", "credit_limit", "low_balance_alert",
                  "daily_limit", "monthly_limit", "daily_spend_cap", "monthly_spend_cap", "duplicate_minutes",
                  "delivery_alert_pct", "no_answer_retries", "allow_loss", "allowed_senders", "blocked_countries"]
        widgets = {"charge_on": forms.RadioSelect, "credit_mode": forms.RadioSelect, "no_answer_retries": forms.RadioSelect,
                   "blocked_countries": forms.SelectMultiple(attrs={"size": 6})}
        help_texts = {"enabled": "Untick to stop this supplier sending. Messages are refused until you tick it again.",
                      "charge_on": "When the supplier pays for a message.",
                      "credit_mode": "Optional. Off: their balance is tracked but traffic never stops for money. "
                                     "Prepaid or Credit limit: we refuse messages they can't pay for.",
                      "credit_limit": "Only used with Credit limit: how much they may owe before traffic stops.",
                      "blocked_countries": "Optional. Messages to these countries are refused. Hold Ctrl (Cmd on "
                                           "a Mac) to pick more than one. Leave empty to allow every country."}

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.fields["route_plan"].empty_label = "No plan: every client with a rate, cheapest first"
        self.fields["no_answer_retries"].required = False  # not sent = keep the safe default (don't resend)

    def clean(self):
        d = super().clean()
        if d.get("no_answer_retries") in (None, ""):
            d["no_answer_retries"] = self.instance.no_answer_retries if self.instance.pk else 0
        if d.get("credit_mode") == Customer.CREDIT_LIMIT and not d.get("credit_limit"):
            self.add_error("credit_limit", "Enter how much they may owe, or choose Prepaid or Off.")
        return d


CUSTOMER_SECTIONS = [
    ("Routing and billing", ["enabled", "route_plan", "charge_on", "no_answer_retries", "allow_loss"]),
    ("Credit (optional)", ["credit_mode", "credit_limit", "low_balance_alert"]),
    ("Limits (optional, all off unless filled in)", ["daily_limit", "monthly_limit", "daily_spend_cap",
                                                     "monthly_spend_cap", "duplicate_minutes", "allowed_senders",
                                                     "blocked_countries"]),
    ("Alerts", ["delivery_alert_pct"]),
]


def customer_sections(form):
    return [(title, [form[f] for f in names]) for title, names in CUSTOMER_SECTIONS]


class VendorForm(forms.ModelForm):
    class Meta:
        model = Vendor
        fields = ["enabled", "route_type", "notes"]
        labels = {"route_type": "What they claim"}
        help_texts = {"enabled": "Untick to stop sending messages to this client. Route plans skip them.",
                      "notes": "Private notes for your team, e.g. contacts or test results."}


class TopUpForm(forms.Form):
    amount = forms.DecimalField(max_digits=14, decimal_places=5,
                                help_text="Money to add, in the supplier's currency. A minus amount takes credit off.")
    note = forms.CharField(max_length=200, required=False,
                           help_text="Optional, e.g. \"Bank transfer 2 Dec\". Kept with the balance history.")
    once = forms.CharField(max_length=36, required=False, widget=forms.HiddenInput)

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        if not self.is_bound:
            self.initial["once"] = str(uuid.uuid4())


@require("wholesale")
def account(request, pk):
    acc = get_object_or_404(Account, pk=pk)
    cust = Customer.objects.filter(account=acc).first()
    vend = Vendor.objects.filter(account=acc).first()
    action = request.POST.get("action")
    if request.method == "POST":
        if action == "enable_customer" and not cust:
            Customer.objects.create(account=acc)
            messages.success(request, f"{acc} can now send wholesale traffic. No limits are on: add any you want below.")
        elif action == "enable_vendor" and not vend:
            Vendor.objects.create(account=acc)
            acc.make_route()
            messages.success(request, f"{acc} is now a client. Add a bind and buy rates.")
        elif action == "customer" and cust:
            form = CustomerForm(request.POST, instance=cust)
            if form.is_valid():
                changes = form_changes(form)
                form.save()
                log(request.user, "wholesale.customer.save", acc, changes=changes)
                messages.success(request, "Saved supplier settings.")
            else:
                for name, errs in form.errors.items():
                    label = form.fields[name].label if name in form.fields else ""
                    for e in errs:
                        messages.error(request, f"Not saved. {label + ': ' if label else ''}{e}")
        elif action == "vendor" and vend:
            form = VendorForm(request.POST, instance=vend)
            if form.is_valid():
                changes = form_changes(form)
                form.save()
                log(request.user, "wholesale.vendor.save", acc, changes=changes)
                messages.success(request, "Saved client settings.")
        elif action == "topup" and cust:
            form = TopUpForm(request.POST)
            if form.is_valid():
                try:
                    with transaction.atomic():
                        LedgerEntry.objects.create(customer=cust, amount=form.cleaned_data["amount"],
                                                   note=form.cleaned_data["note"], user=request.user,
                                                   request_token=form.cleaned_data["once"] or None)
                        Customer.objects.filter(pk=cust.pk).update(balance=F("balance") + form.cleaned_data["amount"])
                except IntegrityError:
                    # Only a replay of the same form (double click, refresh, second tab) is harmless.
                    token, cd = form.cleaned_data["once"], form.cleaned_data
                    first = LedgerEntry.objects.filter(request_token=token).first() if token else None
                    if not first:
                        raise
                    if (first.customer_id, first.amount, first.note) != (cust.pk, cd["amount"], cd["note"]):
                        messages.error(request, "Not saved. This form was already used for a different change. "
                                                "Reload the page and try again.")
                    else:
                        messages.info(request, "That change was already added to the balance, so it wasn't added again.")
                else:
                    log(request.user, "wholesale.topup", acc, amount=str(form.cleaned_data["amount"]))
                    messages.success(request, f"Balance changed by {form.cleaned_data['amount']}.")
        elif action in ("sell", "buy") and request.FILES.get("csv"):
            n, errors = import_rates(SellRate if action == "sell" else BuyRate, acc,
                                     request.FILES["csv"].read().decode("utf-8-sig", "replace"))
            log(request.user, f"wholesale.rates.{action}", acc, rows=n)
            messages.success(request, f"Imported {n} rates.")
            for e in errors[:10]:
                messages.error(request, e)
        return redirect("ws_account", acc.pk)
    per = rolling(request.GET, default="30")
    span = {"created_at__gte": per.start, "created_at__lt": per.end}
    ctx = {"acc": acc, "per": per, "cust": cust, "vend": vend, "nav": acc.nav_key, "currency": wholesale_currency(),
           "customer_form": CustomerForm(instance=cust) if cust else None,
           "customer_sections": customer_sections(CustomerForm(instance=cust)) if cust else [],
           "vendor_form": VendorForm(instance=vend) if vend else None, "topup_form": TopUpForm(),
           "smpp_users": SmppUser.objects.filter(account=acc, role=SmppUser.WHOLESALE).select_related("wholesale"),
           "keys": ApiKey.objects.filter(account=acc), "binds": VendorBind.objects.filter(account=acc),
           "sell_rates": SellRate.objects.filter(account=acc).select_related("country", "network"),
           "buy_rates": BuyRate.objects.filter(account=acc).select_related("country", "network"),
           "ledger": cust.ledger.select_related("user")[:20] if cust else [],
           "sent30": totals(M.objects.filter(customer=acc, **span, test=False)) if cust else None,
           "countries30": by_country(M.objects.filter(customer=acc, **span, test=False)) if cust else [],
           "refusals30": refusal_reasons(M.objects.filter(customer=acc, **span)) if cust else [],
           "failures30": top_failures(M.objects.filter(customer=acc, **span, test=False), 5)
           if cust else [],
           "vendor_failures30": top_failures(M.objects.filter(vendor=acc, **span, test=False), 5)
           if vend else [],
           "carried30": totals(M.objects.filter(vendor=acc, **span, test=False)) if vend else None}
    return render(request, "wholesale/account.html", ctx)


def import_rates(model, acc, text):
    """CSV: country (name, ISO code or dial code), mcc-mnc (blank = whole country), rate."""
    n, errors = 0, []
    for i, row in enumerate(csv.reader(io.StringIO(text)), 1):
        if len(row) < 3:
            continue
        try:
            rate = Decimal(row[2].strip())
        except InvalidOperation:
            if i > 1:
                errors.append(f"Row {i}: rate {row[2]!r} is not a number")
            continue
        country = find_country(row[0])
        if not country:
            errors.append(f"Row {i}: unknown country {row[0]!r}")
            continue
        net = None
        if row[1].strip():
            mcc, _, mnc = row[1].strip().partition("-")
            net = Network.objects.filter(mcc=mcc, mnc=mnc.zfill(2)).first()
            if not net:
                errors.append(f"Row {i}: unknown network {row[1]!r}. Import it on the Networks page first.")
                continue
        model.objects.update_or_create(account=acc, country=country, network=net, defaults={"rate": rate})
        n += 1
    return n, errors


class SmppSettingsForm(forms.ModelForm):
    class Meta:
        model = SmppTestSettings
        fields = ["tps", "test_mode", "test_delivered_pct", "test_price"]
        help_texts = {"tps": "The most messages per second they may send. Extra messages are refused.",
                      "test_mode": "Tick for a test login: nothing is sent to any network.",
                      "test_delivered_pct": "Test logins only: the share of simulated receipts that say delivered.",
                      "test_price": "Test logins only: what each test message costs them. 0 = free."}


@require("wholesale")
def smpp_settings(request, pk):
    su = get_object_or_404(SmppUser, pk=pk, role=SmppUser.WHOLESALE)
    obj, _ = SmppTestSettings.objects.get_or_create(smpp_user=su)
    form = SmppSettingsForm(request.POST or None, instance=obj)
    if request.method == "POST" and form.is_valid():
        form.save()
        log(request.user, "wholesale.smpp_settings", su, test=obj.test_mode)
        messages.success(request, f"Saved {su}. Test mode applies straight away; a new speed limit when they next bind.")
        return redirect("ws_account", su.account_id)
    return render(request, "wholesale/smpp_settings.html", {"form": form, "su": su, "acc": su.account,
                                                            "nav": su.account.nav_key})
