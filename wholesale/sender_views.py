"""The sender's own view: a client-portal login whose account sends SMS out through this portal
(an Outbound SMS customer, over the HTTP API or an SMPP login) sees every message it sent, every
receipt code, replies from handsets, its balance and its own connection details.

Never shown here: which vendor carried a message, what the vendor charged, or anything of another account."""
from core import headfilters
from core.csvsafe import csv_writer
import csv
from datetime import timedelta
from functools import wraps
from urllib.parse import urlparse

from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db.models import Q
from django.http import HttpResponse
from django.shortcuts import render
from django.utils import timezone

from core.access import client_account
from core.codes import explain
from crm.models import SmppUser
from sms.views import _date_range
from .models import ApiKey, Customer, OutboundMessage as M, Reply, SellRate, wholesale_currency
from .views import code_q, codes_in, totals

# What the sender sees for each status (our internal wording mentions vendors).
SENDER_STATUS = {M.REFUSED: "Refused", M.QUEUED: "Queued", M.SUBMITTED: "Sent, waiting for receipt"}


def sender_customer(user):
    """The Outbound SMS customer behind a client-portal login, or None."""
    acc = client_account(user)
    return Customer.objects.filter(account=acc).select_related("account").first() if acc else None


def sender_only(view):
    @wraps(view)
    def wrapper(request, *a, **kw):
        cust = sender_customer(request.user)
        if not cust or request.method != "GET":
            raise PermissionDenied
        return view(request, cust, *a, **kw)
    return wrapper


def _range(f):
    if f.get("date_range"):
        return _date_range(f)
    end = timezone.localtime()
    return end - timedelta(days=7), end


@sender_only
def sent(request, cust):
    f = request.GET
    start, end = _range(f)
    qs = M.objects.filter(customer=cust.account, created_at__range=(start, end)).select_related("country", "network")
    if f.get("status") in dict(M.STATUSES):
        qs = qs.filter(status=f["status"])
    if f.get("destination"):
        qs = qs.filter(destination__contains=f["destination"].lstrip("+").replace(" ", ""))
    if f.get("source"):
        qs = qs.filter(source__icontains=f["source"].strip())
    if f.get("id"):
        qs = qs.filter(message_id=f["id"].strip().lower())
    if f.get("test") in ("0", "1"):
        qs = qs.filter(test=f["test"] == "1")
    codes = [(g, [o for o in opts if not o[0].startswith("vendor")]) for g, opts in codes_in(qs)]
    if f.get("code"):
        qs = qs.filter(code_q(f["code"]))
    if f.get("export") == "csv":
        resp = HttpResponse(content_type="text/csv")
        resp["Content-Disposition"] = f'attachment; filename="sent-sms-{start:%Y%m%d}-{end:%Y%m%d}.csv"'
        w = csv_writer(resp)
        w.writerow(["Date", "Message ID", "From", "To", "Country / network", "Status", "Receipt stat", "Err",
                    "Err meaning", "Network error", "Our answer", "Reason", "Part", "Money out", "Test", "Text"])
        for m in qs.iterator():
            w.writerow([m.created_at.isoformat(), m.message_id, m.source, m.destination, m.network or m.country or "",
                        SENDER_STATUS.get(m.status, m.get_status_display()), m.stat, m.err,
                        explain(f"err:{m.err}").meaning if m.err else "",
                        explain(f"neterr:{m.network_error}").label if m.network_error else "",
                        explain(m.answer_code).label if m.answer_code else "", m.reason,
                        f"{m.part_num}/{m.part_total}" if m.part_total else "", m.charged, "yes" if m.test else "",
                        m.body])
        return resp
    statuses = [(k, SENDER_STATUS.get(k, lbl)) for k, lbl in M.STATUSES]
    page = Paginator(qs, 100).get_page(f.get("page"))
    for m in page:
        m.sender_status = SENDER_STATUS.get(m.status, m.get_status_display())
    return render(request, "wholesale/sender_sent.html", {
        "nav": "my_sent", "page": page, "t": totals(qs), "currency": wholesale_currency(), "f": f,
        "statuses": statuses, "codes": codes, "acc": cust.account, "hb": headfilters.build(request, {
            "message_id": [("id", "Message ID", "text", None)],
            "source": [("source", "Sender ID or number contains", "text", None)],
            "destination": [("destination", "Number contains", "text", None)],
            "status": [("status", "Status", "select", [(k, l, "") for k, l in statuses]),
                       ("code", "Status code", "groups", codes),
                       ("test", "Traffic", "select", [("0", "Live only", "Real messages sent to phones."),
                                                      ("1", "Test only", "Sent with a test key or login, never sent to a phone.")])],
        }, date_col="date"),
        "date_range": f"{start.astimezone():%Y-%m-%d %H:%M} - {end.astimezone():%Y-%m-%d %H:%M}"})


@sender_only
def replies(request, cust):
    f = request.GET
    start, end = _range(f)
    qs = Reply.objects.filter(customer=cust.account, received_at__range=(start, end)).select_related("original")
    if f.get("source"):
        qs = qs.filter(source__contains=f["source"].lstrip("+").replace(" ", ""))
    page = Paginator(qs, 100).get_page(f.get("page"))
    return render(request, "wholesale/sender_replies.html", {
        "nav": "my_replies", "page": page, "n": qs.count(), "f": f,
        "date_range": f"{start.astimezone():%Y-%m-%d %H:%M} - {end.astimezone():%Y-%m-%d %H:%M}"})


def smpp_host(request):
    host = urlparse(settings.SITE_URL).hostname if settings.SITE_URL else ""
    return host or request.get_host().split(":")[0]


@sender_only
def setup(request, cust):
    acc = cust.account
    since = timezone.localtime() - timedelta(days=30)
    recent = M.objects.filter(customer=acc, created_at__gte=since, test=False)
    keys = list(ApiKey.objects.filter(account=acc))
    site = (settings.SITE_URL or request.build_absolute_uri("/")).rstrip("/")
    return render(request, "wholesale/sender_setup.html", {
        "nav": "my_setup", "acc": acc, "cust": cust, "currency": wholesale_currency(), "keys": keys,
        "smpp_users": SmppUser.objects.filter(account=acc, role=SmppUser.WHOLESALE),
        "smpp_host": smpp_host(request), "smpp_port": settings.SMPP_SERVER_PORT,
        "send_url": f"{site}/api/wholesale/send/", "example_key": keys[0].key if keys else "YOUR_API_KEY",
        "rates": SellRate.objects.filter(account=acc).select_related("country", "network"),
        "ledger": cust.ledger.all()[:20], "t30": totals(recent),
        "sent_today": M.objects.filter(customer=acc, created_at__gte=timezone.localtime().replace(
            hour=0, minute=0, second=0, microsecond=0)).exclude(status=M.REFUSED).count()})
