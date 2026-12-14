"""Invoices and statements across every account: what is owed, what is overdue, what was paid."""
from collections import defaultdict
from datetime import date
from decimal import Decimal

from django.contrib import messages
from django.core.paginator import Paginator
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from core.access import require
from core.models import log
from . import models as m
from . import statements as st

STATUSES = [("open", "Not paid yet"), ("overdue", "Overdue"), ("paid", "Paid"), ("all", "Everything")]


def _today():
    return timezone.localdate()


def status_of(doc, today):
    if doc.paid_on:
        return "paid"
    if not doc.sent_at:
        return "draft"
    if doc.due_date and doc.due_date < today:
        return "overdue"
    return "due"


@require("money")
def documents(request):
    today = _today()
    f = request.GET
    if request.method == "POST":
        doc = get_object_or_404(m.Document, pk=request.POST.get("doc"))
        if request.POST.get("action") == "paid":
            try:
                when = date.fromisoformat(request.POST.get("paid_on") or today.isoformat())
            except ValueError:
                when = today
            doc.paid_on, doc.paid_note = min(when, today), request.POST.get("paid_note", "")[:120]
            doc.save(update_fields=["paid_on", "paid_note"])
            log(request.user, "document.paid", doc, changes={"Paid on": ["(not paid)", f"{doc.paid_on:%d %b %Y}"]},
                note=doc.paid_note or None)
            messages.success(request, f"Marked {doc.number} as paid on {doc.paid_on:%d %b %Y}.")
        elif request.POST.get("action") == "unpaid" and doc.paid_on:
            was = f"{doc.paid_on:%d %b %Y}"
            doc.paid_on, doc.paid_note = None, ""
            doc.save(update_fields=["paid_on", "paid_note"])
            log(request.user, "document.unpaid", doc, changes={"Paid on": [was, "(not paid)"]})
            messages.success(request, f"{doc.number} is marked as not paid again.")
        return redirect(request.get_full_path())

    kind = f.get("kind") if f.get("kind") in dict(m.Document.KINDS) else ""
    status = f.get("status") if f.get("status") in dict(STATUSES) else "open"
    qs = m.Document.objects.select_related("account").order_by("-period_start", "account__title")
    if kind:
        qs = qs.filter(kind=kind)
    if f.get("account", "").isdigit():
        qs = qs.filter(account_id=int(f["account"]))
    if status == "open":
        qs = qs.filter(paid_on__isnull=True)
    elif status == "overdue":
        qs = qs.filter(paid_on__isnull=True, sent_at__isnull=False, due_date__lt=today)
    elif status == "paid":
        qs = qs.filter(paid_on__isnull=False)

    # Money still open, per currency (never added across currencies).
    owed_to_us, we_owe, overdue = defaultdict(Decimal), defaultdict(Decimal), defaultdict(Decimal)
    for d in m.Document.objects.filter(paid_on__isnull=True, sent_at__isnull=False).only(
            "kind", "currency", "total", "vat_amount", "due_date"):
        (owed_to_us if d.kind == m.Document.INVOICE else we_owe)[d.currency] += d.total_due
        if d.kind == m.Document.INVOICE and d.due_date and d.due_date < today:
            overdue[d.currency] += d.total_due

    page = Paginator(qs, 100).get_page(f.get("page"))
    rows = []
    for d in page.object_list:
        s = status_of(d, today)
        rows.append({"d": d, "status": s, "key": st.period_key(d.period_start, d.period_end),
                     "late_days": (today - d.due_date).days if s == "overdue" else None})
    accounts = m.Account.objects.filter(documents__isnull=False).distinct().order_by("title")
    return render(request, "crm/documents.html", {
        "nav": "documents", "rows": rows, "page": page, "statuses": STATUSES, "kinds": m.Document.KINDS,
        "f": {"kind": kind, "status": status, "account": f.get("account", "")}, "accounts": accounts,
        "today": today, "owed_to_us": sorted(owed_to_us.items()), "we_owe": sorted(we_owe.items()),
        "overdue": sorted(overdue.items())})
