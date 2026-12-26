from core.csvsafe import csv_writer

from django import forms
from django.contrib import messages
from django.core.paginator import Paginator
from django.db.models import Count, Exists, OuterRef, Q, Subquery
from django.db.models.functions import Coalesce
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from core import numsearch
from core.access import client_account, portal_view, require
from core.models import Country, PaymentTerms
from core.params import as_id, filter_id, safe_back, valid_ids
from core.trunks import configure_trunks, trunk_field
from crm.models import Account
from . import services
from .models import Allocation, BillingGroup, BillingGroupRate, Number

IVR_HELP = ("What callers hear when they ring these numbers. \"Please wait\" (the default) answers and says "
            "\"Please wait and you will be connected in a moment\" until they hang up. Pick another IVR, or "
            "\"No IVR\" to send calls straight to the Client. Only numbers used for voice get it. Listen to them "
            "all under Voice > IVRs.")


def ivr_field():
    from voice.models import Ivr
    return forms.ModelChoiceField(Ivr.objects.all(), required=False, label="IVR (for calls)",
                                  empty_label="No IVR: send calls straight to the Client", help_text=IVR_HELP)


def default_ivr_id():
    from voice.library_setup import default_menu
    m = default_menu()
    return m.pk if m else None


def set_ivr(numbers, menu, use_for="both"):
    """Put the chosen IVR (or none) on the numbers that take calls. SMS-only numbers are left alone."""
    if use_for == "sms":
        return 0
    ids = [n.pk for n in numbers if n.billing_group.routing_type in ("voice", "both")]
    done = 0
    for i in range(0, len(ids), 5000):
        done += Number.objects.filter(pk__in=ids[i:i + 5000]).update(ivr=menu)
    return done



class BillingGroupForm(forms.ModelForm):
    class Meta:
        model = BillingGroup
        fields = ["supplier", "title", "routing_type", "number_type", "country", "network", "currency",
                  "blocked", "active", "own_use", "note", "billing_increment_first", "billing_increment_next",
                  "min_duration", "allow_partial_match", "acd", "asr", "max_duration",
                  "restrict_overlapping", "concurrent_limit"]
        widgets = {"note": forms.Textarea(attrs={"rows": 2}), "routing_type": forms.RadioSelect}
        labels = {"billing_increment_first": "First billing block (sec)",
                  "billing_increment_next": "Then bill every (sec)", "min_duration": "Minimum billed (sec)",
                  "max_duration": "Maximum billed (sec)", "acd": "ACD target (sec)", "asr": "ASR target (%)",
                  "concurrent_limit": "Max concurrent calls", "allow_partial_match": "Allow partial number match",
                  "restrict_overlapping": "Restrict overlapping calls"}
        help_texts = {
            "supplier": "The company these numbers come from. They pay us for traffic to them.",
            "title": "Shown to clients on their monthly statements.",
            "routing_type": "Whether these numbers take SMS, calls or both.",
            "number_type": "Optional label for the kind of number, e.g. mobile. Lets you filter the list by it.",
            "country": "Country of the numbers. Numbers typed in local format get its dialling code.",
            "network": "Optional. The mobile network, e.g. EE. Shown in lists and filters.",
            "currency": "The currency the supplier pays us in, and the rates below are in.",
            "blocked": "Tick to keep recording traffic to these numbers but stop passing it on or paying for it.",
            "active": "Untick to retire the range. Its numbers and history are kept.",
            "note": "Private note for your team.",
            "billing_increment_first": "Seconds billed for the start of a call. 60 and 60 = per-minute billing; 1 and 1 = per second.",
            "billing_increment_next": "After the first block, calls are billed in blocks of this many seconds.",
            "min_duration": "Calls shorter than this are billed as this many seconds. 0 = no minimum.",
            "max_duration": "Calls longer than this are only billed up to it. Blank = no maximum.",
            "acd": "Optional. The average answered call length the supplier promised, in seconds. Voice stats "
                   "(by billing group) marks the range Below target when the real figure is lower. Blank = no check.",
            "asr": "Optional. The share of calls answered that the supplier promised, in %. Voice stats (by "
                   "billing group) marks the range Below target when the real figure is lower. Blank = no check.",
            "allow_partial_match": "Optional. Also take calls whose dialled number starts with one of these "
                                   "numbers, e.g. 442079460000 also takes 4420794600001. Off = exact match only.",
            "restrict_overlapping": "Optional. Refuse a new call to a number that's already on a call. "
                                    "Off = numbers can take several calls at once.",
            "concurrent_limit": "Optional. The most calls at once across all numbers in this range; extra calls "
                                "are refused. Blank = no limit.",
        }

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        if not self.instance.pk and not self.initial.get("currency"):
            from core.models import portal_default_currency
            self.initial["currency"] = portal_default_currency()  # long list: start on the usual one


class RateForm(forms.ModelForm):
    class Meta:
        model = BillingGroupRate
        # Time-of-day bands (Day/Evening/Weekend) are hidden: billing charges one rate around the clock.
        fields = ["channel", "slot", "payment_terms", "rate_in", "rate_out"]
        labels = {"rate_in": "Supplier pays us", "rate_out": "We pay the client"}
        help_texts = {"channel": "Whether this rate is for SMS or calls.",
                      "slot": "Up to three rate sets, e.g. one for monthly and one for weekly payment terms.",
                      "payment_terms": "The supplier's payment terms this rate goes with.",
                      "rate_in": "What the supplier pays us per SMS, or per minute for calls.",
                      "rate_out": "What we pay the client by default. You can change it when you allocate."}

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.fields["payment_terms"].empty_label = "Choose terms"
        for f in ("rate_in", "rate_out"):
            self.fields[f].widget.attrs.update({"placeholder": "0.00000", "step": "0.00001", "inputmode": "decimal"})


class BaseRateFormSet(forms.BaseInlineFormSet):
    routing_type = None

    def clean(self):
        super().clean()
        seen, channels = set(), None
        if self.routing_type:
            channels = BillingGroup(routing_type=self.routing_type).channels
        for f in self.forms:
            if not getattr(f, "cleaned_data", None) or f.cleaned_data.get("DELETE"):
                continue
            d = f.cleaned_data
            if not d.get("channel"):
                continue
            if channels and d["channel"] not in channels:
                raise forms.ValidationError(
                    f"There's a {d['channel'].upper()} rate, but this group is only used for "
                    f"{' and '.join(c.upper() for c in channels)}. Change “Used for” or clear that rate.")
            key = (d["channel"], d.get("slot"))
            if key in seen:
                raise forms.ValidationError(
                    f"Two {d['channel'].upper()} rates use Terms {d.get('slot')}. Each needs its own slot.")
            seen.add(key)


RateFormSet = forms.inlineformset_factory(
    BillingGroup, BillingGroupRate, form=RateForm, formset=BaseRateFormSet, extra=0, max_num=18, can_delete=True)


def _rate_formset(data, group, default_terms):
    """Existing rates, plus empty rows for every channel/slot not used yet. The first row per
    channel is the simple one shown by default; the rest appear under “Add rates for other payment terms”."""
    existing = list(group.rates.select_related("time_of_day")) if group.pk else []
    all_day = lambda t: t is None or (t.start_time is None and t.end_time is None)  # noqa: E731
    used = {(r.channel, r.slot) for r in existing if all_day(r.time_of_day)}
    initial = [{"channel": ch, "slot": slot, "payment_terms": default_terms, "rate_in": None, "rate_out": None}
               for slot in (1, 2, 3) for ch in ("sms", "voice") if (ch, slot) not in used]
    Fs = forms.inlineformset_factory(BillingGroup, BillingGroupRate, form=RateForm, formset=BaseRateFormSet,
                                     extra=len(initial), max_num=18, can_delete=True)
    fs = Fs(data, instance=group, initial=initial)
    first = set()
    for f in fs.forms:
        ch = f["channel"].value()
        slot = str(f["slot"].value())
        tod = f.instance.time_of_day if f.instance.pk else None
        f.is_simple = ch not in first and slot == "1" and (all_day(tod) if f.instance.pk else True)
        if f.is_simple:
            first.add(ch)
    return fs


def _group_qs():
    # Counted per group in small sub-queries. Counting over a join of numbers and their allocations
    # multiplied rows (numbers x allocations) and took seconds on a big portal.
    numbers = Number.objects.filter(billing_group=OuterRef("pk")).order_by().values("billing_group")
    allocated = Allocation.objects.filter(number=OuterRef("pk"), ends_at__isnull=True)
    return BillingGroup.objects.select_related("supplier", "country", "currency", "number_type").annotate(
        n_total=Coalesce(Subquery(numbers.annotate(c=Count("pk")).values("c")), 0),
        n_alloc=Coalesce(Subquery(numbers.filter(Exists(allocated)).annotate(c=Count("pk")).values("c")), 0),
    ).order_by("country__name", "title")


@require("numbers")
def group_list(request):
    qs = _group_qs()
    f = request.GET
    if f.get("supplier"):
        qs = filter_id(qs, "supplier_id", f["supplier"])
    if f.get("country"):
        qs = filter_id(qs, "country_id", f["country"])
    if f.get("routing"):
        qs = qs.filter(routing_type=f["routing"])
    if f.get("blocked") in ("0", "1"):
        qs = qs.filter(blocked=f["blocked"] == "1")
    if f.get("q"):
        qs = qs.filter(title__icontains=f["q"])
    if request.method == "POST":
        ids = valid_ids(request.POST.getlist("ids"))
        action = request.POST.get("action")
        sel = BillingGroup.objects.filter(pk__in=ids)
        if action in ("block", "unblock"):
            n = sel.update(blocked=action == "block")
            messages.success(request, f"{action.title()}ed {n} billing groups.")
        return redirect(request.get_full_path())
    page = Paginator(qs, 50).get_page(f.get("page"))
    return render(request, "inventory/group_list.html", {
        "page": page, "nav": "groups", "f": f,
        "suppliers": Account.objects.filter(is_supplier=True),
        "countries": Country.objects.filter(billinggroup__isnull=False).distinct(),
    })


@require("numbers")
def group_edit(request, pk=None):
    obj = get_object_or_404(BillingGroup, pk=pk) if pk else None
    form = BillingGroupForm(request.POST or None, instance=obj,
                            initial={"supplier": as_id(request.GET.get("supplier"))} if not obj else None)
    form.fields["supplier"].queryset = Account.objects.filter(is_supplier=True)
    for f, label in (("supplier", "Choose supplier"), ("country", "Choose country"), ("currency", "Choose currency"),
                     ("number_type", "Any")):
        form.fields[f].empty_label = label
    sup = Account.objects.filter(pk=as_id(request.GET.get("supplier")) or 0).first() if not obj else None
    default_terms = (sup.payment_terms_id if sup and sup.payment_terms_id else
                     PaymentTerms.objects.filter(title="30/45").values_list("pk", flat=True).first())
    if sup and sup.currency_id and not obj:
        form.initial.setdefault("currency", sup.currency_id)
    rates = _rate_formset(request.POST or None, obj or BillingGroup(), default_terms)
    rates.routing_type = request.POST.get("routing_type") if request.method == "POST" else None
    from sms.models import BlockRule
    from sms import rules as R
    group_rules = R.rules_for(BlockRule.GROUP, group=obj).exclude(rule_type=BlockRule.LIMIT) if obj else []
    rules_form = R.QuickRulesForm(request.POST or None, prefix="rules",
                                  initial={"limit": R.initial_limit(BlockRule.GROUP, group=obj)} if obj else None)
    if request.method == "POST" and form.is_valid() and rates.is_valid() and rules_form.is_valid():
        from core.audit import form_changes, formset_changes
        changes = form_changes(form)
        changes.update(formset_changes(rates, lambda f, i: f"Rate {f.cleaned_data.get('slot') or i} "
                                                           f"({f.cleaned_data.get('channel') or 'sms'})"))
        g = form.save()
        rates.instance = g
        rates.save()
        BlockRule.objects.filter(scope=BlockRule.GROUP, billing_group=g,
                                 pk__in=valid_ids(request.POST.getlist("remove_rule"))).delete()
        R.save_quick(rules_form, BlockRule.GROUP, group=g, reason="Set on billing group")
        from core.models import log
        log(request.user, "billing_group.save" if obj else "billing_group.add", g, changes=changes)
        messages.success(request, f"Saved billing group “{g.title}”.")
        return redirect("group_detail", g.pk)
    voice_fields = [form[n] for n in ("billing_increment_first", "billing_increment_next", "min_duration", "max_duration",
                                      "concurrent_limit", "acd", "asr")]
    return render(request, "inventory/group_form.html", {"form": form, "rates": rates, "obj": obj, "nav": "groups",
                                                         "voice_fields": voice_fields, "rules_form": rules_form,
                                                         "group_rules": group_rules})


@require("numbers")
def group_detail(request, pk):
    g = get_object_or_404(_group_qs(), pk=pk)
    return redirect(f"/numbers/?group={g.pk}")


class AddNumbersForm(forms.Form):
    MODES = [("range", "Range start + quantity"), ("list", "Paste a list"), ("csv", "Upload a CSV file")]
    billing_group = forms.ModelChoiceField(
        BillingGroup.objects.select_related("supplier"),
        help_text="The range the numbers belong to. It sets their supplier, country and rates.")
    mode = forms.ChoiceField(choices=MODES, widget=forms.RadioSelect, initial="range",
                             help_text="How you'll give us the numbers.")
    start = forms.CharField(required=False, label="First number",
                            help_text="The lowest number, e.g. 447700900000.")
    quantity = forms.IntegerField(required=False, min_value=1, max_value=100000,
                                  help_text="How many numbers, counting up from the first.")
    numbers = forms.CharField(required=False, widget=forms.Textarea(attrs={"rows": 6}),
                              help_text="One per line, or comma separated. Spaces and + are ignored.")
    file = forms.FileField(required=False, help_text="The first column that looks like a phone number is used.")
    other_country = forms.BooleanField(required=False, label="Allow numbers from another country",
                                       help_text="Tick if some numbers really are from a different country "
                                                 "from the billing group's.")
    outside_prefix = forms.BooleanField(required=False, label="Allow numbers outside the supplier's prefixes",
                                        help_text="Only matters if the supplier has number prefixes set on their "
                                                  "account. Tick to add numbers that don't start with one of them.")
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["ivr"] = ivr_field()


@require("numbers")
def add_numbers(request):
    form = AddNumbersForm(request.POST or None, request.FILES or None,
                          initial={"billing_group": as_id(request.GET.get("group")), "ivr": default_ivr_id()})
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        group = d["billing_group"]
        dial = group.country.dial_code or ""
        skipped = []
        try:
            if d["mode"] == "range":
                if not d["quantity"]:
                    raise ValueError("Enter how many numbers are in the range.")
                start = services.upload_number(d["start"])
                if not start and (d["start"] or "").strip():
                    raise ValueError("The starting number has letters or other characters in it. Type digits only.")
                nums = services.range_numbers(services.to_international([start], dial)[0], d["quantity"])
            else:
                if d["mode"] == "list":
                    text = d["numbers"]
                else:
                    if not d["file"]:
                        raise ValueError("Choose a CSV file.")
                    from imports.reader import read_limited
                    raw = read_limited(d["file"])
                    try:
                        text = raw.decode("utf-8-sig")
                    except UnicodeDecodeError:
                        text = raw.decode("latin-1")
                services.check_text(text)
                nums = services.to_international(services.parse_number_list(text), dial)
                skipped = services.rejected_lines(text) if d["mode"] == "list" else []
            if not nums:
                raise ValueError("No phone numbers found. Numbers need 6 to 15 digits, with the country code.")
            bad = services.number_mismatches(group, nums)
            if bad.other_country and not d["other_country"]:
                foreign = bad.other_country
                raise ValueError(f"{len(foreign):,} of these don't start with +{dial} ({group.country.name}), "
                                 f"for example +{foreign[0]}. Check the billing group, or tick “Allow numbers "
                                 "from another country”.")
            if bad.outside_prefixes and not d["outside_prefix"]:
                outside = bad.outside_prefixes
                prefixes = list(group.supplier.prefixes.values_list("prefix", flat=True))
                raise ValueError(f"{len(outside):,} of these don't start with {group.supplier}'s number prefixes "
                                 f"({', '.join(prefixes)}), for example +{outside[0]}. Check the billing group, "
                                 "or tick “Allow numbers outside the supplier's prefixes”.")
        except ValueError as e:
            form.add_error(None, str(e))
        else:
            res = services.add_numbers(d["billing_group"], nums, user=request.user)
            n = len(res.created)
            msg = f"Added {n:,} number{'' if n == 1 else 's'} to {d['billing_group'].title}."
            if n and group.routing_type in ("voice", "both"):
                set_ivr(Number.objects.filter(number__in=res.created).select_related("billing_group"), d["ivr"])
                msg += f" Calls to them get the IVR “{d['ivr']}”." if d["ivr"] else " Calls go straight to the Client."
            if res.duplicates:
                msg += f" Skipped {len(res.duplicates):,} that already exist."
            if res.taken:
                msg += (f" Skipped {len(res.taken):,} already held by another company on this switch "
                        f"(e.g. +{res.taken[0]}). A number can only be in one portal; ask the platform admin "
                        "if it should move to you.")
            if skipped:
                msg += f" Ignored {len(skipped)} line{'s' if len(skipped) > 1 else ''} with no valid number " \
                       f"(e.g. “{skipped[0]}”)."
            messages.success(request, msg)
            return redirect(f"/numbers/?group={d['billing_group'].pk}")
    return render(request, "inventory/add_numbers.html", {"form": form, "nav": "addnumbers"})


PAGE_SIZES = [10, 50, 200, 500, 1000]


def _parse_since(v):
    from django.utils.dateparse import parse_datetime
    try:
        d = parse_datetime(v or "")
    except ValueError:
        return None
    return d if d and timezone.is_aware(d) else (timezone.make_aware(d) if d else None)


def _numbers_qs(request):
    active = Allocation.objects.filter(number=OuterRef("pk"), ends_at__isnull=True)
    qs = Number.objects.select_related("billing_group__supplier", "billing_group__country").annotate(
        is_alloc=Exists(active))
    acc = client_account(request.user)
    if acc:
        qs = qs.filter(allocations__client=acc, allocations__ends_at__isnull=True)
    f = request.GET
    if f.get("group"):
        qs = filter_id(qs, "billing_group_id", f["group"])
    if f.get("supplier"):
        qs = filter_id(qs, "billing_group__supplier_id", f["supplier"])
    if f.get("country"):
        qs = filter_id(qs, "billing_group__country_id", f["country"])
    since = _parse_since(f.get("since"))
    if f.get("client"):
        client_id = as_id(f["client"])
        extra = {"allocations__starts_at__gte": since} if since else {}
        # All conditions must refer to the same allocation.
        qs = (qs.filter(allocations__client_id=client_id, allocations__ends_at__isnull=True, **extra)
              if client_id else qs.none())
    status = f.get("status")
    if status == "free":
        qs = qs.filter(is_alloc=False, blocked=False)
    elif status == "allocated":
        qs = qs.filter(is_alloc=True)
    elif status == "blocked":
        qs = qs.filter(blocked=True)
    if f.get("routing") == "sms":
        qs = qs.filter(billing_group__routing_type__in=["sms", "both"])
    elif f.get("routing") == "voice":
        qs = qs.filter(billing_group__routing_type__in=["voice", "both"])
    qs = numsearch.filter_number(qs, "number", f, "q")
    return qs.distinct()


@portal_view("numbers")
def number_list(request):
    if not request.user.is_authenticated:
        return redirect("login")
    qs = _numbers_qs(request)
    if request.GET.get("export") == "csv":
        return _export_numbers(qs, client_account(request.user), request.GET)
    per = request.GET.get("per", "50")
    per = min(max(int(per), 10), 1000) if per.isdigit() else 50
    page = Paginator(qs, per).get_page(request.GET.get("page"))
    numbers = list(page.object_list)
    allocs = {}
    for a in (Allocation.objects.filter(number_id__in=[n.pk for n in numbers], ends_at__isnull=True)
              .select_related("client", "payment_terms").order_by("channel")):
        allocs.setdefault(a.number_id, []).append(a)
    rows = [(n, allocs.get(n.pk, [])) for n in numbers]
    stats = Number.objects.aggregate(total=Count("pk"), blocked=Count("pk", filter=Q(blocked=True)))
    stats["allocated"] = Allocation.objects.filter(ends_at__isnull=True).values("number").distinct().count()
    stats["free"] = stats["total"] - stats["allocated"] - stats["blocked"]
    return render(request, "inventory/number_list.html", {
        "page": page, "rows": rows, "f": request.GET, "nav": "numbers", "stats": stats, "per": per,
        "page_sizes": PAGE_SIZES, "since": _parse_since(request.GET.get("since")),
        "since_client": Account.objects.filter(pk=as_id(request.GET.get("client")) or 0).first()
        if request.GET.get("since") else None,
        "is_client": bool(client_account(request.user)),
        "groups": BillingGroup.objects.select_related("supplier"),
        "suppliers": Account.objects.filter(is_supplier=True),
        "clients": Account.objects.filter(is_client=True),
        "countries": Country.objects.filter(billinggroup__isnull=False).distinct(),
    })


def _export_numbers(qs, own=None, f=None):
    """CSV of the filtered numbers. Streams, so 100k+ rows don't time out."""
    from django.http import StreamingHttpResponse

    class Echo:
        def write(self, v):
            return v

    name = "numbers"
    if f and f.get("client"):
        c = Account.objects.filter(pk=as_id(f["client"]) or 0).first()
        name = f"{c.title} numbers" if c else name
    name += f" {timezone.localdate():%Y-%m-%d}"
    from itertools import islice

    w = csv_writer(Echo())

    def rows():
        yield w.writerow(["number", "country", "supplier" if not own else "", "billing_group", "usable_for",
                          "status", "sms_client", "voice_client", "terms", "date_allocated"])
        numbers = qs.iterator(chunk_size=2000)
        while batch := list(islice(numbers, 2000)):
            alloc_qs = Allocation.objects.filter(ends_at__isnull=True, number_id__in=[n.pk for n in batch])
            if own:
                alloc_qs = alloc_qs.filter(client=own)
            allocs = {}
            for a in alloc_qs.select_related("client", "payment_terms"):
                allocs.setdefault(a.number_id, {})[a.channel] = a
            for n in batch:
                yield from _export_row(w, n, allocs.get(n.pk, {}), own)

    resp = StreamingHttpResponse(rows(), content_type="text/csv")
    resp["Content-Disposition"] = f'attachment; filename="{name}.csv"'
    return resp


def _export_row(w, n, a, own):
    first = a.get("sms") or a.get("voice")
    yield w.writerow([n.number, n.billing_group.country, "" if own else n.billing_group.supplier,
                      n.billing_group.title, n.billing_group.get_routing_type_display(),
                      "blocked" if n.blocked else ("allocated" if a else "free"),
                      a["sms"].client if "sms" in a else "", a["voice"].client if "voice" in a else "",
                      first.payment_terms or "" if first else "", first.starts_at.date() if first else ""])



CHANNEL_CHOICES = [("both", "SMS & voice (whatever each number supports)"), ("sms", "SMS only"),
                   ("voice", "Voice only")]


def _channels(value):
    return None if value in ("", "both", None) else [value]


class AllocateForm(forms.Form):
    client = forms.ModelChoiceField(Account.objects.filter(is_client=True).exclude(client_kind=Account.ROUTE),
                                    help_text="Who gets the numbers. Their traffic is passed on to this client. "
                                              "Only numbers Clients are listed: a wholesale route takes traffic to "
                                              "any number, not numbers of its own.")
    trunk = trunk_field()
    use_for = forms.ChoiceField(choices=CHANNEL_CHOICES, initial="both", label="Use for",
                                help_text="Which traffic the client gets on these numbers.")
    payment_terms = forms.ModelChoiceField(PaymentTerms.objects.all(), required=False,
                                           help_text="How often the client is paid, e.g. 30/45 = every 30 days, "
                                                     "paid 45 days later.")
    all_terms = forms.BooleanField(required=False, label="Same rate for all payment terms",
                                   help_text="Tick to use this rate whatever terms the supplier pays on.")
    rate_out = forms.DecimalField(required=False, max_digits=10, decimal_places=5, min_value=0,
                                  help_text="Client payout per SMS (or per minute for voice). Leave blank to use the billing group's default for each channel.")
    service = forms.CharField(required=False, max_length=Allocation._meta.get_field("service").max_length,
                              help_text="Voice only. A label for the call service, "
                                                        "shown on call records, e.g. \"Premium\".")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        configure_trunks(self)
        self.fields["ivr"] = ivr_field()
        # Right after "Use for", so it sits with the other call choices.
        order = list(self.fields)
        order.remove("ivr")
        order.insert(order.index("use_for") + 1, "ivr")
        self.order_fields(order)


def _carry(request):
    """The selection (ids or 'all matching' + filters) to re-post on the confirm step."""
    keep = [("ids", v) for v in request.POST.getlist("ids")]
    keep += [(k, v) for k, v in request.POST.items() if k.startswith("f_") or k == "select_all_matching"]
    return keep


@require("numbers")
def bulk_action(request):
    if request.method != "POST":
        return redirect("number_list")
    ids = valid_ids(request.POST.getlist("ids"))
    select_all = request.POST.get("select_all_matching") == "1"
    action = request.POST.get("action")
    back = safe_back(request, "/numbers/")
    if select_all:
        request.GET = request.GET.copy()
        for k in ("group", "supplier", "country", "client", "status", "routing", "q", "q_match"):
            if request.POST.get("f_" + k):
                request.GET[k] = request.POST["f_" + k]
        numbers = list(_numbers_qs(request))
    else:
        numbers = list(Number.objects.filter(pk__in=ids).select_related("billing_group"))
    if not numbers:
        messages.error(request, "Select at least one number.")
        return redirect(back)

    if action == "allocate":
        from sms.models import BlockRule
        from sms import rules as R
        confirm = bool(request.POST.get("confirm"))
        form = AllocateForm(request.POST if confirm else None, initial={"ivr": default_ivr_id()})
        rules_form = R.QuickRulesForm(request.POST if confirm else None, prefix="rules")
        if form.is_valid() and rules_form.is_valid():
            d = form.cleaned_data
            rates = None
            if d["rate_out"] is not None:
                rates = [dict(slot=1, payment_terms=d["payment_terms"], time_of_day=None,
                              rate_out=d["rate_out"])]
            started = timezone.now()
            created, moved = services.allocate(numbers, d["client"], d["payment_terms"], d["all_terms"], rates,
                                               d["service"], channels=_channels(d["use_for"]),
                                           user=request.user, trunk=d["trunk"], ivr=d["ivr"])
            msg = f"Allocated {created:,} numbers to {d['client']}."
            if created and d["use_for"] != "sms":
                msg += f" Calls get the IVR “{d['ivr']}”." if d["ivr"] else " Calls go straight to the Client."
            if moved:
                msg += f" {moved:,} were moved from another client."
            if any(rules_form.cleaned_data.get(k) for k in ("limit", "senders", "prefixes")):
                rules_form.cleaned_data.setdefault("limit", None)
                if not rules_form.cleaned_data["limit"]:  # blank here means "leave the client's limit as it is"
                    rules_form.cleaned_data["limit"] = R.initial_limit(BlockRule.CLIENT, account=d["client"])
                n = R.save_quick(rules_form, BlockRule.CLIENT, account=d["client"], reason="Set when allocating")
                if n:
                    msg += f" Updated {n} blocking rule{'s' if n != 1 else ''} for {d['client']}."
            messages.success(request, msg)
            from urllib.parse import urlencode
            return redirect("/numbers/?" + urlencode({"client": d["client"].pk, "since": started.isoformat(),
                                                      "per": 200}))
        already = sum(1 for n in numbers if n.current_allocation)
        client_rules = {}
        for r in BlockRule.objects.filter(scope=BlockRule.CLIENT).select_related("account"):
            client_rules.setdefault(r.account_id, []).append(str(r))
        return render(request, "inventory/allocate.html", {
            "rules_form": rules_form, "client_rules": client_rules,
            "form": form, "numbers": numbers[:20], "count": len(numbers), "already": already,
            "carry": _carry(request), "back": back, "nav": "numbers"})

    if action in ("unallocate", "block", "unblock", "delete", "move", "ivr") and not request.POST.get("confirm"):
        from voice.models import Ivr
        return render(request, "inventory/confirm.html", {
            "ivrs": Ivr.objects.all() if action == "ivr" else None, "default_ivr": default_ivr_id() if action == "ivr" else None,
            "action": action, "count": len(numbers), "numbers": numbers[:20], "carry": _carry(request),
            "back": back, "nav": "numbers", "groups": BillingGroup.objects.select_related("supplier"),
            "channel_choices": CHANNEL_CHOICES})

    if action == "unallocate":
        n = services.unallocate(numbers, channels=_channels(request.POST.get("use_for")), user=request.user)
        messages.success(request, f"Unallocated {n:,} numbers.")
    elif action in ("block", "unblock"):
        n = services.set_blocked(numbers, action == "block", user=request.user)
        messages.success(request, f"{action.title()}ed {n:,} numbers.")
    elif action == "move":
        g = get_object_or_404(BillingGroup, pk=request.POST.get("target_group"))
        n = services.move_to_group(numbers, g, user=request.user)
        messages.success(request, f"Moved {n:,} numbers to {g.title}.")
    elif action == "ivr":
        from voice.models import Ivr
        menu = get_object_or_404(Ivr, pk=request.POST.get("ivr")) if request.POST.get("ivr") else None
        n = set_ivr(numbers, menu)
        skipped = len(numbers) - n
        msg = (f"{n:,} numbers now answer calls with the IVR “{menu}”." if menu
               else f"Calls to {n:,} numbers now go straight to their Client.")
        if skipped:
            msg += f" Skipped {skipped:,} that are for SMS only."
        messages.success(request, msg)
    elif action == "delete":
        deleted, kept = services.delete_numbers(numbers, user=request.user)
        msg = f"Deleted {deleted:,} numbers."
        if kept:
            msg += f" Kept {kept:,} that have SMS history (block them instead)."
        messages.success(request, msg)
    return redirect(back)


class QuantityForm(forms.Form):
    billing_group = forms.ModelChoiceField(BillingGroup.objects.select_related("supplier"), required=False,
                                           empty_label="Any billing group",
                                           help_text="Take numbers only from this range. Any = from every range.")
    country = forms.ModelChoiceField(Country.objects.filter(billinggroup__isnull=False).distinct(), required=False,
                                     empty_label="Any country",
                                     help_text="Take numbers only from this country.")
    quantity = forms.IntegerField(min_value=1, max_value=200000, label="How many numbers",
                                  help_text="We take this many free numbers, in order, so there's no need to tick them.",
                                  widget=forms.NumberInput(attrs={"placeholder": "e.g. 5000"}))


def _free_numbers(group=None, country=None, use_for="both"):
    active = Allocation.objects.filter(number=OuterRef("pk"), ends_at__isnull=True)
    qs = Number.objects.filter(blocked=False).annotate(is_alloc=Exists(active)).filter(is_alloc=False)
    if group:
        qs = qs.filter(billing_group=group)
    if country:
        qs = qs.filter(billing_group__country=country)
    if use_for == "sms":
        qs = qs.filter(billing_group__routing_type__in=["sms", "both"])
    elif use_for == "voice":
        qs = qs.filter(billing_group__routing_type__in=["voice", "both"])
    return qs.select_related("billing_group").order_by("number")


@require("numbers")
def allocate_quantity(request):
    """Allocate the next N free numbers (optionally from one billing group or country) in one go."""
    from sms.models import BlockRule
    from sms import rules as R
    data = request.POST if request.method == "POST" else None
    qform = QuantityForm(data, initial={"billing_group": as_id(request.GET.get("group")),
                                        "country": as_id(request.GET.get("country"))})
    form = AllocateForm(data, initial={"client": as_id(request.GET.get("client")), "ivr": default_ivr_id()})
    rules_form = R.QuickRulesForm(data, prefix="rules")
    g = qform["billing_group"].value()
    c = qform["country"].value()
    use_for = form["use_for"].value() or "both"
    free = _free_numbers(BillingGroup.objects.filter(pk=as_id(g) or 0).first(), Country.objects.filter(pk=as_id(c) or 0).first(),
                         use_for)
    n_free = free.count()
    if data is not None and qform.is_valid() and form.is_valid() and rules_form.is_valid():
        qty = qform.cleaned_data["quantity"]
        if qty > n_free:
            qform.add_error("quantity", f"Only {n_free:,} free numbers match. Lower the amount or widen the range.")
        else:
            d = form.cleaned_data
            rates = None
            if d["rate_out"] is not None:
                rates = [dict(slot=1, payment_terms=d["payment_terms"], time_of_day=None,
                              rate_out=d["rate_out"])]
            started = timezone.now()
            created, _ = services.allocate(list(free[:qty]), d["client"], d["payment_terms"], d["all_terms"], rates,
                                           d["service"], channels=_channels(d["use_for"]),
                                           user=request.user, trunk=d["trunk"], ivr=d["ivr"])
            if any(rules_form.cleaned_data.get(k) for k in ("limit", "senders", "prefixes")):
                if not rules_form.cleaned_data.get("limit"):
                    rules_form.cleaned_data["limit"] = R.initial_limit(BlockRule.CLIENT, account=d["client"])
                R.save_quick(rules_form, BlockRule.CLIENT, account=d["client"], reason="Set when allocating")
            messages.success(request, f"Allocated {created:,} numbers to {d['client']}.")
            from urllib.parse import urlencode
            return redirect("/numbers/?" + urlencode({"client": d["client"].pk, "since": started.isoformat(),
                                                      "per": 200}))
    client_rules = {}
    for r in BlockRule.objects.filter(scope=BlockRule.CLIENT):
        client_rules.setdefault(r.account_id, []).append(str(r))
    free_by_group = [{"g": r["billing_group_id"], "c": r["billing_group__country_id"],
                      "r": r["billing_group__routing_type"], "n": r["n"]}
                     for r in _free_numbers().order_by().values("billing_group_id", "billing_group__country_id",
                                                                "billing_group__routing_type").annotate(n=Count("pk"))]
    return render(request, "inventory/allocate_quantity.html", {
        "qform": qform, "form": form, "rules_form": rules_form, "n_free": n_free, "nav": "numbers",
        "client_rules": client_rules, "free_by_group": free_by_group})
