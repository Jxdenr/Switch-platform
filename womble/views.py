"""Number allocations pages (the womble protocol): settings, Clients, runs, the Client file."""
from datetime import timedelta
from decimal import Decimal

from django import forms
from django.contrib import messages
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from core.access import require
from core.models import Currency, portal_default_currency
from core.validators import NOT_NEGATIVE
from crm.models import Account

from . import services
from .models import WombleClient, WombleHit, WombleRun, WombleSettings


class SettingsForm(forms.ModelForm):
    class Meta:
        model = WombleSettings
        fields = ["daily", "daily_supplier", "daily_hour", "min_sid_count", "seeds_per_client", "auto_expand"]

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.fields["daily_supplier"].queryset = Account.objects.filter(is_supplier=True).order_by("title")
        self.fields["daily_hour"].validators.append(_hour)
        self.fields["daily_hour"].widget.attrs.update(min=0, max=23)
        self.fields["seeds_per_client"].widget.attrs.update(min=1, max=200)

    def clean_seeds_per_client(self):
        v = self.cleaned_data["seeds_per_client"]
        if not 1 <= v <= 200:
            raise forms.ValidationError("Between 1 and 200 ranges.")
        return v

    def clean(self):
        d = super().clean()
        if d.get("daily") and not d.get("daily_supplier"):
            self.add_error("daily_supplier", "Pick the Supplier whose traffic the daily run looks at.")
        return d


def _hour(v):
    if v is not None and not 0 <= v <= 23:
        raise forms.ValidationError("An hour from 0 to 23.")


class ClientForm(forms.ModelForm):
    class Meta:
        model = WombleClient
        fields = ["client", "rate_out", "apps", "active"]
        help_texts = {"client": "The Client that gets new ranges from the daily run."}

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.fields["client"].queryset = Account.objects.filter(is_client=True).order_by("title")
        self.fields["rate_out"].validators += NOT_NEGATIVE

    def clean_client(self):
        c = self.cleaned_data["client"]
        if WombleClient.objects.filter(client=c).exclude(pk=self.instance.pk).exists():
            raise forms.ValidationError("This Client is already on the list. Edit its row instead.")
        return c


class BuildForm(forms.Form):
    supplier = forms.ModelChoiceField(Account.objects.none(), help_text="Whose traffic to take the seeds from.")
    client = forms.ModelChoiceField(Account.objects.none(), help_text="Who gets the numbers.")
    hours = forms.IntegerField(label="Look back (hours)", initial=24, min_value=1, max_value=24 * 7,
                               help_text="Seeds come from the Supplier's SMS in this many hours up to now.")
    seeds = forms.IntegerField(label="Ranges", initial=30, min_value=1, max_value=200,
                               help_text="How many of the busiest 100k ranges to use. 30 ranges = 3,000 numbers.")
    apps = forms.CharField(label="Only these apps", required=False, max_length=300,
                           help_text="Optional: sender IDs, comma separated. Only SMS from these apps count.")
    rate_in = forms.DecimalField(label="Money in per SMS", max_digits=10, decimal_places=5, min_value=0,
                                 required=False,
                                 help_text="What the Supplier pays us. Blank = the Supplier's rate card for each range.")
    rate_out = forms.DecimalField(label="Money out per SMS", max_digits=10, decimal_places=5, min_value=0,
                                  help_text="What we pay the Client per SMS to these numbers.")
    currency = forms.ModelChoiceField(Currency.objects.all(), help_text="The currency of both rates.")

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.fields["supplier"].queryset = Account.objects.filter(is_supplier=True).order_by("title")
        self.fields["client"].queryset = Account.objects.filter(is_client=True).order_by("title")
        if not self.is_bound:
            self.fields["currency"].initial = portal_default_currency()


@require("numbers")
def overview(request):
    st = services.settings_for_portal()
    sform = SettingsForm(request.POST if request.POST.get("form") == "settings" else None, instance=st,
                         prefix="s")
    edit = WombleClient.objects.filter(pk=request.GET.get("edit") or 0).first()
    cform = ClientForm(request.POST if request.POST.get("form") == "client" else None, instance=edit, prefix="c")
    if request.method == "POST":
        if request.POST.get("form") == "settings" and sform.is_valid():
            sform.save()
            messages.success(request, "Saved.")
            return redirect("womble")
        if request.POST.get("form") == "client" and cform.is_valid():
            cform.save()
            messages.success(request, f"{cform.instance.client} is on the daily run.")
            return redirect("womble")
    runs = (WombleRun.objects.select_related("supplier", "client", "currency")
            .order_by("-created_at")[:100])
    rows = [services.summary(r) | {"run": r} for r in runs]
    hits = WombleHit.objects.select_related("number", "number__run__client")[:50]
    return render(request, "womble/overview.html", {
        "nav": "womble", "st": st, "sform": sform, "cform": cform, "editing": edit,
        "clients": WombleClient.objects.select_related("client"), "rows": rows, "hits": hits})


@require("numbers")
def build(request):
    form = BuildForm(request.POST or None, initial={"supplier": request.GET.get("supplier")})
    seeds = None
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        until = timezone.now()
        since = until - timedelta(hours=d["hours"])
        apps = {a.strip().lower() for a in d["apps"].split(",") if a.strip()} or None
        seeds = services.find_seeds(d["supplier"], since, until, limit=d["seeds"], exclude=services.used_blocks(),
                                    apps=apps)
        if not seeds:
            form.add_error(None, "No new ranges in that window: the Supplier sent nothing there, or every busy block "
                                 "already went to a Client. Look back further or pick other apps.")
        else:
            for s in seeds:
                found = services.card_rate_in(d["supplier"], s) if d["rate_in"] is None else None
                s["rate_in"] = d["rate_in"] if d["rate_in"] is not None else (found[0] if found else None)
            rate_in = d["rate_in"] if d["rate_in"] is not None else next(
                (s["rate_in"] for s in seeds if s["rate_in"] is not None), Decimal("0"))
            try:
                run = services.build_run(d["supplier"], d["client"], seeds, rate_in, d["rate_out"], d["currency"],
                                         since, until, user=request.user)
            except ValueError as e:
                form.add_error(None, str(e))
            else:
                messages.success(request, "Draft ready. Check it, then press Load to allocate the numbers.")
                return redirect("womble_run", pk=run.pk)
    return render(request, "womble/build.html", {"nav": "womble", "form": form})


@require("numbers")
def run_detail(request, pk):
    run = get_object_or_404(WombleRun.objects.select_related("supplier", "client", "currency"), pk=pk)
    seeds = run.seeds.select_related("country", "billing_group")
    return render(request, "womble/run.html", {
        "nav": "womble", "run": run, "s": services.summary(run), "seeds": seeds,
        "email": services.email_text(run), "hits": WombleHit.objects.filter(number__run=run).select_related("number")})


@require("numbers")
@require_POST
def run_action(request, pk):
    run = get_object_or_404(WombleRun, pk=pk)
    action = request.POST.get("action")
    try:
        if action == "load":
            allocated, skipped = services.load_run(run, user=request.user)
            messages.success(request, f"Allocated {allocated:,} numbers to {run.client}."
                             + (f" {skipped:,} were already taken and skipped." if skipped else ""))
        elif action == "cancel":
            services.cancel_run(run, user=request.user)
            messages.success(request, "Cancelled. Its ranges are free for another run.")
        elif action == "emailed":
            services.mark_emailed(run, request.POST.get("note", "")[:200], user=request.user)
            messages.success(request, "Marked as sent to the Client.")
        else:
            messages.error(request, "Unknown action.")
    except ValueError as e:
        messages.error(request, str(e))
    return redirect("womble_run", pk=run.pk)


@require("numbers")
def run_file(request, pk):
    run = get_object_or_404(WombleRun, pk=pk)
    resp = HttpResponse(services.client_file(run),
                        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    resp["Content-Disposition"] = f'attachment; filename="{services.file_name(run)}"'
    return resp


@require("numbers")
@require_POST
def client_remove(request, pk):
    get_object_or_404(WombleClient, pk=pk).delete()
    messages.success(request, "Removed from the daily run. Numbers already given stay where they are.")
    return redirect("womble")


@require("numbers")
def insights(request):
    """What the traffic looks like: in and out, busiest destinations, ranges and numbers, top apps and the
    strongest destination + app pairs, and how the ranges already given to Clients are doing."""
    from core.periods import rolling

    from . import insights as I
    per = rolling(request.GET, default="1")
    suppliers = Account.objects.filter(is_supplier=True).order_by("title")
    want = request.GET.get("supplier", "")
    if want == "":
        sup = services.settings_for_portal().daily_supplier
    elif want == "all":
        sup = None
    else:
        # An unknown Supplier is an error, never a quiet switch to every Supplier.
        sup = get_object_or_404(suppliers, pk=want) if want.isdigit() else None
        if sup is None:
            raise Http404("No such Supplier.")
    r = I.traffic(sup, per.start, per.end)
    peak = max(r["hours_utc"]) or 1
    hours = [(h, n, round(n * 100 / peak)) for h, n in enumerate(r["hours_utc"])]
    return render(request, "womble/insights.html", {
        "nav": "womble", "per": per, "r": r, "suppliers": suppliers, "sup": sup, "hours": hours})
