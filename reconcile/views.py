"""Bill checks: upload someone's bill or CDRs (or an old platform's records), match its columns, and
compare it with our records for the same period. Under Money; needs the Money area."""
from datetime import timedelta

from django import forms
from django.contrib import messages
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from core.access import require
from core.models import log
from core.timezones import choices as zone_choices
from crm.models import Account
from imports import reader
from . import engine, fields
from .models import Reconciliation as R

TOLERANCES = [(60, "1 minute"), (300, "5 minutes"), (900, "15 minutes"), (3600, "1 hour")]


def _last_month():
    first_this = timezone.localdate().replace(day=1)
    last = first_this - timedelta(days=1)
    return last.replace(day=1), last


class SettingsForm(forms.ModelForm):
    purpose = forms.ChoiceField(
        label="What is this file", choices=R.PURPOSES, widget=forms.RadioSelect, initial=R.BILL,
        help_text="A bill or CDRs: what a supplier or client says the traffic was. Old platform: records from the "
                  "system you're moving from, to check this switch counts the same.")
    account = forms.ModelChoiceField(
        label="Company", queryset=Account.objects.none(), required=False, empty_label="Whole portal (every company)",
        help_text="Whose traffic the file covers. Pick Whole portal for an old platform's records of everyone.")
    traffic = forms.ChoiceField(
        label="Traffic", choices=R.TRAFFIC, widget=forms.RadioSelect, initial=R.SMS_IN,
        help_text="SMS to our numbers: SMS suppliers sent to numbers we hold. Outbound SMS: messages suppliers "
                  "sent through us to phones. Voice: answered calls.")
    side = forms.ChoiceField(
        label="Which side", choices=R.SIDES, widget=forms.RadioSelect, initial=R.SUPPLIER,
        help_text="Supplier side: what the company sent to us, and what they pay us for it. Client side: what we "
                  "passed to them, and what we pay them for it.")
    first_day = forms.DateField(label="From", widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
                                help_text="First day the file covers.")
    last_day = forms.DateField(label="To", widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
                               help_text="Last day the file covers, included.")
    file_time_zone = forms.ChoiceField(
        label="Time zone of the file", choices=[("", "The company's billing time zone")],
        required=False,
        help_text="The zone the file's times and its period are in. Our records are cut in the same zone, so both "
                  "sides cover the same hours. Usually UTC.")

    class Meta:
        model = R
        fields = ["purpose", "account", "traffic", "side", "first_day", "last_day", "file_time_zone"]

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.fields["account"].queryset = Account.objects.order_by("title")
        self.fields["file_time_zone"].choices = [("", "The company's billing time zone")] + zone_choices()
        if not self.instance.pk:
            self.initial.setdefault("first_day", _last_month()[0])
            self.initial.setdefault("last_day", _last_month()[1])

    def clean(self):
        d = super().clean()
        if d.get("purpose") == R.BILL and not d.get("account"):
            self.add_error("account", "Pick the company whose bill or CDRs this is.")
        if d.get("first_day") and d.get("last_day"):
            if d["last_day"] < d["first_day"]:
                self.add_error("last_day", "The last day is before the first day.")
            elif (d["last_day"] - d["first_day"]).days > 366:
                self.add_error("last_day", "Check a year or less at a time.")
        if not d.get("file_time_zone"):
            acc = d.get("account")
            d["file_time_zone"] = getattr(acc, "billing_time_zone", "") or "UTC"
        return d


class UploadForm(SettingsForm):
    file = forms.FileField(
        label="The file",
        help_text="Excel (.xlsx or .xls), CSV, Word tables (.docx), Apple Numbers or .ods, up to 15 MB. An invoice "
                  "with one line per destination, or CDRs with one line per SMS or call. Title lines above the "
                  "column names are fine.")

    class Meta(SettingsForm.Meta):
        fields = SettingsForm.Meta.fields


def _best_sheet(sheets):
    """The sheet with the most rows whose columns we recognise."""
    def score(s):
        return (sum(1 for k in fields.auto_map(s["headers"]) if k), len(s["rows"]))
    return max(range(len(sheets)), key=lambda i: score(sheets[i]))


@require("money")
def start(request):
    form = UploadForm(request.POST or None, request.FILES or None)
    if request.method == "POST" and form.is_valid():
        try:
            sheets = reader.read(form.cleaned_data["file"])
        except reader.FileProblem as e:
            form.add_error("file", str(e))
        else:
            rec = form.save(commit=False)
            rec.file_time_zone = form.cleaned_data["file_time_zone"]
            rec.created_by = request.user
            rec.filename = form.cleaned_data["file"].name[:200]
            rec.sheets = [{"name": s["name"], "headers": s["headers"], "rows": s["rows"]} for s in sheets]
            rec.sheet = _best_sheet(rec.sheets)
            rec.mapping = fields.auto_map(rec.current["headers"])
            rec.save()
            rec.report = engine.run(rec)
            rec.save(update_fields=["report"])
            log(request.user, "reconcile.check", rec.filename, rows=len(rec.current["rows"]))
            return redirect("reconcile_check", rec.pk)
    recent = R.objects.select_related("account", "created_by")[:20]
    return render(request, "reconcile/start.html", {"form": form, "recent": recent, "nav": "reconcile"})


@require("money")
def check(request, pk):
    rec = get_object_or_404(R, pk=pk)
    form = SettingsForm(request.POST or None, instance=rec)
    if request.method == "POST":
        sheet = request.POST.get("sheet", str(rec.sheet))
        if sheet.isdigit() and int(sheet) < len(rec.sheets) and int(sheet) != rec.sheet:
            rec.sheet = int(sheet)
            rec.mapping = fields.auto_map(rec.current["headers"])
        else:
            used, mapping = set(), []
            for j in range(len(rec.current["headers"])):
                key = request.POST.get(f"c{j}-column", "")
                key = key if key in fields.BY_KEY and key not in used else ""
                used.add(key)
                mapping.append(key)
            rec.mapping = mapping
        tol = request.POST.get("tolerance", "")
        if tol.isdigit() and int(tol) in dict(TOLERANCES):
            rec.tolerance = int(tol)
        if form.is_valid():
            rec = form.save(commit=False)
            rec.file_time_zone = form.cleaned_data["file_time_zone"]
            rec.report = engine.run(rec)
            rec.save()
            return redirect("reconcile_check", rec.pk)
    sheet = rec.current
    first = sheet["rows"][0] if sheet.get("rows") else []
    cols = [{"j": j, "header": h or f"Column {j + 1}", "key": rec.mapping[j] if j < len(rec.mapping) else "",
             "example": first[j] if j < len(first) else ""} for j, h in enumerate(sheet["headers"])]
    r = rec.report or {}
    return render(request, "reconcile/check.html", {
        "rec": rec, "form": form, "cols": cols, "fields": fields.FIELDS, "r": r, "nav": "reconcile",
        "tolerances": TOLERANCES, "measures": set(r.get("measures", [])), "voice": rec.traffic == R.VOICE,
        "differ": [c for c in r.get("countries", []) if c["state"] != "same"]})


@require("money")
def unmatched(request, pk):
    rec = get_object_or_404(R, pk=pk)
    resp = HttpResponse(engine.unmatched_csv(rec), content_type="text/csv")
    resp["Content-Disposition"] = f'attachment; filename="only-one-side-{rec.pk}.csv"'
    return resp


@require("money")
@require_POST
def delete(request, pk):
    rec = get_object_or_404(R, pk=pk)
    rec.delete()
    messages.success(request, "Check deleted, with the file's rows. Our records are untouched.")
    return redirect("reconcile_start")
