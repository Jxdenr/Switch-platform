"""Batch import pages: upload, check, import. Portal owners only: one file can change everything."""
from django import forms
from django.contrib import messages
from django.db import transaction
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from core.access import owner_required
from core.models import log
from . import ai, engine, reader, template
from . import kinds as K
from .models import ImportBatch


class UploadForm(forms.Form):
    file = forms.FileField(
        label="Your file",
        help_text="Excel (.xlsx or old .xls), CSV, Word (tables in a .docx), Apple Numbers or .ods, up to 15 MB. "
                  "Our template, or your old platform's own exports and rate sheets: title lines above the column names are fine, and we match the columns for you.")
    existing = forms.ChoiceField(
        label="If something is already in your portal",
        choices=[(ImportBatch.SKIP, "Leave it as it is"), (ImportBatch.UPDATE, "Update it with the file's values")],
        initial=ImportBatch.SKIP, widget=forms.RadioSelect,
        help_text="Something with the same company name, login name, number or price. Leaving it is safest; "
                  "nothing is ever deleted either way.")
    connections = forms.ChoiceField(
        label="Imported connections start",
        choices=[(ImportBatch.OFF, "Switched off (recommended)"), (ImportBatch.AS_FILE, "As the file says")],
        initial=ImportBatch.OFF, widget=forms.RadioSelect,
        help_text="Off means nothing tries to connect, and no bind-down alerts fire, until you switch each "
                  "connection on once its other side is ready.")


def _match(sheet):
    kind = K.BY_KEY.get(K.guess_kind(sheet["name"], sheet["headers"]))
    sheet["kind"] = kind.key if kind else ""
    sheet["mapping"] = _auto_map(kind, sheet["headers"])
    sheet["ai"] = False


def _auto_map(kind, headers):
    if not kind:
        return [""] * len(headers)
    used, out = set(), []
    for h in headers:
        key = K.match_column(kind, h)
        out.append(key if key and key not in used else "")
        used.add(key)
    return out


@owner_required
def start(request):
    form = UploadForm(request.POST or None, request.FILES or None)
    if request.method == "POST" and form.is_valid():
        try:
            sheets = reader.read(form.cleaned_data["file"])
        except reader.FileProblem as e:
            form.add_error("file", str(e))
        else:
            for s in sheets:
                _match(s)
            note = ""
            if any(ai.needs_help(s) for s in sheets):
                if ai.available(request.tenant):
                    changed = ai.suggest(sheets)
                    note = ("AI matched the columns we couldn't place by name. Check them below." if changed
                            else "" if changed == 0 else
                            "AI column matching isn't answering right now: pick the columns yourself below.")
                else:
                    note = "Some columns couldn't be matched by name: pick them yourself below."
            batch = ImportBatch.objects.create(
                created_by=request.user, filename=form.cleaned_data["file"].name[:200], sheets=sheets,
                existing=form.cleaned_data["existing"], connections=form.cleaned_data["connections"], ai_note=note)
            batch.report = engine.run(batch, request.user)
            batch.save(update_fields=["report"])
            log(request.user, "import.check", batch.filename, rows=batch.row_count)
            return redirect("import_check", batch.pk)
    recent = ImportBatch.objects.select_related("created_by")[:20]
    return render(request, "imports/start.html", {"form": form, "recent": recent, "nav": "import",
                                                  "kinds": K.KINDS})


def _apply_post(batch, post):
    if post.get("existing") in (ImportBatch.SKIP, ImportBatch.UPDATE):
        batch.existing = post["existing"]
    if post.get("connections") in (ImportBatch.OFF, ImportBatch.AS_FILE):
        batch.connections = post["connections"]
    for i, s in enumerate(batch.sheets):
        kind = post.get(f"s{i}-kind", s.get("kind", ""))
        kind = kind if kind in K.BY_KEY else ""
        if kind != s.get("kind"):
            s["kind"], s["ai"] = kind, False
            s["mapping"] = _auto_map(K.BY_KEY.get(kind), s["headers"])
            continue
        if not kind:
            continue
        valid = {c.key for c in K.BY_KEY[kind].cols}
        mapping, used, current = [], set(), s.get("mapping") or []
        for j in range(len(s["headers"])):
            key = post.get(f"s{i}c{j}-column", current[j] if j < len(current) else "")
            key = key if key in valid and key not in used else ""
            used.add(key)
            mapping.append(key)
        s["mapping"] = mapping


@owner_required
def check(request, pk):
    batch = get_object_or_404(ImportBatch, pk=pk)
    if request.method == "POST":
        if batch.status == ImportBatch.IMPORTED:
            return redirect("import_check", batch.pk)
        _apply_post(batch, request.POST)
        if request.POST.get("action") == "import":
            with transaction.atomic():
                # A second click or tab waits here, then finds the batch already imported.
                batch = ImportBatch.objects.select_for_update().get(pk=batch.pk)
                if batch.status == ImportBatch.IMPORTED:
                    messages.info(request, "That file was already imported, so nothing was imported twice.")
                    return redirect("import_check", batch.pk)
                _apply_post(batch, request.POST)
                report = engine.import_now(batch, request.user)
            messages.success(request, f"Imported {report['good']:,} rows from {batch.filename}."
                             + (f" {report['problem_total']:,} rows with problems were left out."
                                if report["problem_total"] else ""))
        else:
            batch.report = engine.run(batch, request.user)
            batch.save()
        return redirect("import_check", batch.pk)
    sheets = []
    for i, s in enumerate(batch.sheets):
        kind = K.BY_KEY.get(s.get("kind"))
        first = s["rows"][0] if s.get("rows") else []
        cols, current = [], s.get("mapping") or []
        for j, h in enumerate(s["headers"]):
            key = current[j] if j < len(current) else ""
            secret = any(w in K.norm(h) for w in ai.SECRET_WORDS) or key == "password"
            cols.append({"j": j, "header": h or f"Column {j + 1}", "key": key,
                         "example": "•••" if secret and j < len(first) and first[j] else (first[j] if j < len(first) else ""),
                         "help": kind.col(key).help if kind and key else ""})
        missing = [c.label for c in kind.cols if c.required and c.key not in (s.get("mapping") or [])] if kind else []
        sheets.append({"i": i, "name": s["name"], "kind": kind, "cols": cols, "rows": len(s.get("rows", [])),
                       "ai": s.get("ai"), "missing": missing, "skipped": s.get("skipped_above") or []})
    return render(request, "imports/check.html", {
        "batch": batch, "r": batch.report, "sheets": sheets, "kinds": K.KINDS, "nav": "import",
        "imported": batch.status == ImportBatch.IMPORTED})


@owner_required
@require_POST
def delete(request, pk):
    batch = get_object_or_404(ImportBatch, pk=pk)
    if batch.status == ImportBatch.IMPORTED:
        return redirect("import_check", batch.pk)  # the record of an import stays
    batch.delete()
    messages.success(request, "Upload thrown away. Nothing in your portal changed.")
    return redirect("import_start")


@owner_required
def template_xlsx(request):
    resp = HttpResponse(template.workbook(),
                        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    resp["Content-Disposition"] = 'attachment; filename="import-template.xlsx"'
    return resp


@owner_required
def template_csv(request, kind):
    k = K.BY_KEY.get(kind)
    if not k:
        raise Http404
    resp = HttpResponse(template.csv_for(k), content_type="text/csv")
    resp["Content-Disposition"] = f'attachment; filename="{k.key}.csv"'
    return resp


@owner_required
def guide(request):
    return render(request, "imports/guide.html", {"steps": template.STEPS, "tips": template.TIPS,
                                                  "kinds": K.KINDS, "nav": "import"})
