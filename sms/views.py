import hmac
from datetime import datetime, time, timedelta

from django import forms
from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import Case, Count, F, Q, Sum, When
from django.http import HttpResponse, HttpResponseForbidden, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from core.access import machine_endpoint, client_account, portal_view, require
from core.codes import explain
from core.csvstream import csv_download
from core.params import MAX_ID, as_id, as_int, filter_id, safe_back
from core.models import log
from crm.models import Account, HttpEndpoint, SmppUser, Smsc
from . import routing
from .models import BlockRule, Message

COLUMNS = [  # key, label, default on. Ordered by what people look for first (Jaden, 2026-12-21): when it
    # came, to which number, from which sender, what happened, then who it came from and went to.
    ("received_at", "Date", True), ("destination", "Destination", True), ("source", "Source", True),
    ("status", "Status", True), ("status_code", "Status code", True),
    ("supplier", "Supplier", True), ("client", "Client", True), ("body", "Message", True),
    ("registered_delivery", "Receipt asked for", False),
    ("supplier_code", "Our answer to supplier", False), ("client_code", "Client's answer", False),
    ("dest_ton", "Recipient number type", False), ("source_ton", "Sender number type", False),
    ("dest_npi", "Recipient number plan", False), ("source_npi", "Sender number plan", False),
    ("billing_group", "Billing group", False),
    ("rate_in", "Rate in", False), ("rate_out", "Rate out", False),
]


def allowed_columns(user):
    """Clients never see who supplied their traffic or what it cost us; team members without
    Money see no rates."""
    from core.access import can
    hidden = set()
    if client_account(user):
        hidden |= {"supplier", "rate_in", "billing_group", "supplier_code"}
    elif not can(user, "money"):
        hidden |= {"rate_in", "rate_out"}
    return [c for c in COLUMNS if c[0] not in hidden]


def _date_range(f):
    """'2026-08-01 00:00 - 2026-08-31 23:59' (same format as the old platform) or from/to fields."""
    tz = timezone.get_current_timezone()
    # Dashboard links retain the exact resolved bounds alongside the editable minute range.
    try:
        a, b = datetime.fromisoformat(f.get("range_start", "")), datetime.fromisoformat(f.get("range_end", ""))
        if timezone.is_aware(a) and timezone.is_aware(b) and a <= b:
            return a.astimezone(tz), b.astimezone(tz)
    except (ValueError, TypeError):
        pass
    raw = f.get("date_range", "")
    start = end = None
    if " - " in raw:
        a, b = raw.split(" - ", 1)
        try:
            start = timezone.make_aware(datetime.strptime(a.strip(), "%Y-%m-%d %H:%M"), tz)
            end = timezone.make_aware(datetime.strptime(b.strip(), "%Y-%m-%d %H:%M"), tz) + timedelta(seconds=59)
        except ValueError:
            pass
    if not start:
        today = timezone.localdate()
        start = timezone.make_aware(datetime.combine(today - timedelta(days=6), time.min), tz)
        end = timezone.make_aware(datetime.combine(today, time.max), tz)
    return start, end


def _filtered(request):
    f = request.GET
    start, end = _date_range(f)
    qs = Message.objects.filter(received_at__range=(start, end)).select_related("supplier", "client", "billing_group__supplier")
    acc = client_account(request.user)
    if acc:
        qs = qs.filter(client=acc)
    for key, field in [("supplier", "supplier_id"), ("client", "client_id"), ("smpp_bind", "smpp_user_id"),
                       ("smsc", "smsc_id"), ("http_bind", "http_endpoint_id"), ("status", "status"),
                       ("code", "client_code"), ("supplier_code", "supplier_code")]:
        if f.get(key):
            qs = filter_id(qs, field, f[key]) if field.endswith("_id") else qs.filter(**{field: f[key]})
    if f.get("status_code"):
        # Same rule as Message.status_code: the Client's answer once we tried to pass it on, else ours.
        qs = qs.annotate(shown_code=_effective_code()).filter(shown_code=f["status_code"])
    if f.get("outcome") and Message.outcome_q(f["outcome"]) is not None:
        qs = qs.filter(Message.outcome_q(f["outcome"]))
    if f.get("source"):
        qs = qs.filter(source__icontains=f["source"])
    if f.get("destination"):
        qs = qs.filter(destination__contains=f["destination"].lstrip("+"))
    if f.get("text"):
        qs = qs.filter(body__icontains=f["text"])
    return qs, start, end


def _csv_value(m, k):
    if k in ("supplier", "client", "billing_group"):
        return getattr(m, k) or ""
    if k in ("client_code", "supplier_code"):
        return explain(getattr(m, k)).label if getattr(m, k) else ""
    if k == "status":
        return m.get_outcome_display()
    if k == "status_code":
        return explain(m.status_code).label if m.status_code else ""
    return getattr(m, k)


def _effective_code():
    """Message.status_code as a database expression: the Client's answer once we tried to pass it on, else ours."""
    return Case(When(Q(status__in=[Message.FORWARDED, Message.FAILED]) & ~Q(client_code=""), then=F("client_code")),
                default=F("supplier_code"))


def status_codes_seen(qs):
    """[(key, label, tip)] of the codes the Status code column shows for these rows."""
    keys = (qs.annotate(shown_code=_effective_code()).exclude(shown_code="").order_by("shown_code")
            .values_list("shown_code", flat=True).distinct()[:200])
    return [(k, explain(k).label, explain(k).tip) for k in keys]


def codes_seen(qs, field):
    """[(key, label)] of the codes in these rows, for a filter dropdown: only codes that happened."""
    keys = qs.exclude(**{field: ""}).values_list(field, flat=True).distinct().order_by(field)[:200]
    return [(k, explain(k).label, explain(k).tip) for k in keys]


@portal_view("sms")
def records(request):
    qs, start, end = _filtered(request)
    columns = allowed_columns(request.user)
    allowed = {k for k, _, _ in columns}
    cols = [c for c in request.GET.getlist("col") if c in allowed] or [k for k, _, on in columns if on]
    if request.GET.get("export") == "csv":
        log(request.user, "sms.export", f"{start:%Y-%m-%d}..{end:%Y-%m-%d}")
        return csv_download(f"sms-{start:%Y%m%d}-{end:%Y%m%d}.csv", [lbl for k, lbl, _ in columns if k in cols],
                            ([_csv_value(m, k) for k, _, _ in columns if k in cols]
                             for m in qs.iterator(chunk_size=5000)))
    totals = qs.aggregate(n=Count("pk"), due_in=Sum("rate_in"), due_out=Sum("rate_out"),
                          failed=Count("pk", filter=Q(status=Message.FAILED)))
    page = Paginator(qs, as_int(request.GET.get("per"), 50, 10, 1000)).get_page(request.GET.get("page"))
    is_client = bool(client_account(request.user))
    head_filters, active, clear_all = _header_filters(request, is_client)
    # Filters whose column is hidden (or that came in on a link, e.g. from the dashboard) ride along as hidden
    # fields, so changing the dates or another filter keeps them. Their chips above the table can remove them.
    shown = {x["param"] for k, h in head_filters.items() if k in cols for x in h["filters"]}
    keep = [(k, v) for k in request.GET if k not in shown and k not in
            ("page", "export", "date_range", "col", "range_start", "range_end") for v in request.GET.getlist(k) if v]
    return render(request, "sms/records.html", {
        "page": page, "f": request.GET, "nav": "records", "totals": totals, "columns": columns, "cols": cols,
        "date_range": f"{start.astimezone():%Y-%m-%d %H:%M} - {end.astimezone():%Y-%m-%d %H:%M}",
        "is_client": is_client, "head_filters": head_filters, "active_filters": active, "clear_all": clear_all, "keep": keep,
        "codes": head_filters["client_code"]["filters"][0]["options"],
    })


def _header_filters(request, is_client):
    """The filters that open from the table's column headers, keyed by column, and the ones in use (shown as
    removable chips above the table, so a filter on a hidden column is never invisible).
    Each filter: (param, label, "select" or "text", options [(value, label, tip)] or None)."""
    def pick(objs, label=str):
        return [(str(o.pk), label(o), "") for o in objs]
    outcomes = [(v, l, Message.OUTCOME_TIPS[v]) for v, l in Message.OUTCOMES]
    status_codes = status_codes_seen(_filtered_without(request, "status_code"))
    by_col = {
        "destination": [("destination", "Number contains", "text", None)],
        "source": [("source", "Sender contains", "text", None)],
        "status": [("outcome", "Status", "select", outcomes)],
        "status_code": [("status_code", "Status code", "select", status_codes)],
        "client_code": [("code", "Client's answer", "select", codes_seen(_filtered_without(request, "code"), "client_code"))],
        "body": [("text", "Text contains", "text", None)],
    }
    if not is_client:
        by_col["supplier"] = [("supplier", "Supplier", "select", pick(Account.objects.filter(is_supplier=True))),
                              ("smpp_bind", "SMPP bind", "select", pick(SmppUser.objects.all(), lambda u: u.title))]
        by_col["client"] = [("client", "Client", "select", pick(Account.objects.filter(is_client=True))),
                            ("http_bind", "HTTP bind", "select",
                             pick(HttpEndpoint.objects.select_related("account"), lambda e: f"{e.account} · {e.title}"))]
        by_col["supplier_code"] = [("supplier_code", "Our answer to supplier", "select",
                                    codes_seen(_filtered_without(request, "supplier_code"), "supplier_code"))]
    head, active = {}, []
    for col, filters in by_col.items():
        rows, used = [], []
        for param, label, kind, options in filters:
            v = request.GET.get(param, "")
            rows.append({"param": param, "label": label, "kind": kind, "options": options or [], "value": v})
            if v:
                used.append(param)
                q = request.GET.copy()
                for k in (param, "page"):
                    q.pop(k, None)
                active.append({"label": label, "value": next((l for k, l, _ in options or [] if k == v), v),
                               "clear": q.urlencode()})
        q = request.GET.copy()
        for k in used + ["page"]:
            q.pop(k, None)
        head[col] = {"filters": rows, "on": bool(used), "clear": q.urlencode()}
    q = request.GET.copy()
    for k in [x["param"] for h in head.values() for x in h["filters"]] + ["code", "page"]:
        q.pop(k, None)
    return head, active, q.urlencode()


def _filtered_without(request, key):
    """The same rows with one filter left out, so its dropdown still offers the other choices."""
    g = request.GET.copy()
    g.pop(key, None)
    r = type("R", (), {"GET": g, "user": request.user})()
    return _filtered(r)[0]


@portal_view("sms")
def ticker(request):
    if request.GET.get("format") == "json":
        qs = Message.objects.select_related("client").order_by("-received_at")
        acc = client_account(request.user)
        if acc:
            qs = qs.filter(client=acc)
        if request.GET.get("after"):
            qs = qs.filter(pk__gt=as_int(request.GET["after"], 0, 0, MAX_ID))
        rows = [{"id": m.pk, "at": timezone.localtime(m.received_at).strftime("%H:%M:%S"),
                 "client": str(m.client or "—"), "source": m.source, "destination": m.destination,
                 "body": m.body[:160], "status": m.get_outcome_display(), "outcome": m.outcome, "failed": m.status == Message.FAILED,
                 "outcome_tip": f"{Message.OUTCOME_TIPS[m.outcome]} Detail: {m.get_status_display()}.",
                 "status_code": explain(m.status_code).label if m.status_code else "",
                 "status_tip": (f"{m.get_status_display()}. {explain(m.status_code).tip}" if m.status_code else ""),
                 "code": explain(m.client_code).label if m.client_code else "",
                 "code_tip": explain(m.client_code).tip if m.client_code else ""} for m in qs[:50]]
        return JsonResponse({"rows": rows})
    return render(request, "sms/ticker.html", {"nav": "ticker"})


@require("money")
def stats(request):
    qs, start, end = _filtered(request)
    by = request.GET.get("by", "supplier_client")
    if by not in ("supplier_client", "supplier", "client", "group", "day", "bind"):
        by = "supplier_client"
    group_fields = {"supplier_client": ["supplier__title", "client__title", "payment_terms", "currency"],
                    "supplier": ["supplier__title", "currency"], "client": ["client__title", "currency"],
                    "day": ["received_at__date", "currency"],
                    "bind": ["supplier__title", "smpp_user__title", "smsc__title", "currency"]}[by]
    rows = (qs.exclude(status__in=[Message.NO_ROUTE, Message.BLOCKED]).values(*group_fields)
            .annotate(count=Count("pk"), due_in=Sum("rate_in"), due_out=Sum("rate_out"))
            .annotate(margin=F("due_in") - F("due_out")).order_by(*group_fields))
    for r in rows:
        r["pct"] = (r["margin"] / r["due_in"] * 100) if r["due_in"] else 0
    from core.codes import breakdown
    codes = breakdown(qs.values_list("client_code").annotate(n=Count("pk")).values_list("client_code", "n"))
    from .refusals import totals
    sent_back = None if client_account(request.user) else totals("sms", start, end)
    return render(request, "sms/stats.html", {
        "rows": rows, "by": by, "f": request.GET, "nav": "stats", "group_fields": group_fields, "codes": codes,
        "sent_back": sent_back,
        "date_range": f"{start.astimezone():%Y-%m-%d %H:%M} - {end.astimezone():%Y-%m-%d %H:%M}"})


@require("sms")
@require_POST
def resend(request, pk):
    m = get_object_or_404(Message, pk=pk)
    # Claim the resend in one UPDATE, so a double click or a second tab sends it to the client once.
    # A resend still running (up to FORWARD_TIMEOUT) blocks another; after that a failed SMS can be resent again.
    now = timezone.now()
    recent = now - timedelta(seconds=settings.FORWARD_TIMEOUT + 5)
    claimed = (Message.objects.filter(pk=m.pk, status=Message.FAILED, http_endpoint__isnull=False)
               .filter(Q(last_attempt_at__isnull=True) | Q(last_attempt_at__lt=recent))
               .update(last_attempt_at=now))
    if not claimed:
        messages.info(request, "That SMS is already being resent or isn't failed any more, so it wasn't sent again.")
        return redirect(safe_back(request, "sms_records"))
    m.refresh_from_db()
    ok = routing.forward(m)
    log(request.user, "sms.resend", m.uuid, ok=ok)
    (messages.success if ok else messages.error)(request, "Forwarded." if ok else f"Still failing: {m.last_error}")
    return redirect(safe_back(request, "sms_records"))


class BlockRuleForm(forms.ModelForm):
    supplier = forms.ModelChoiceField(Account.objects.filter(is_supplier=True), required=False, empty_label="Choose supplier",
                                      help_text="Everything this supplier sends us.")
    client = forms.ModelChoiceField(Account.objects.filter(is_client=True), required=False, empty_label="Choose client",
                                    help_text="Everything going to this client (all their numbers).")
    customer = forms.ModelChoiceField(Account.objects.filter(wholesale_customer__isnull=False), required=False,
                                      empty_label="Choose wholesale customer",
                                      help_text="Everything this customer sends us to route to vendors.")

    class Meta:
        model = BlockRule
        fields = ["scope", "supplier", "client", "customer", "billing_group", "rule_type", "value", "reason"]
        widgets = {"scope": forms.RadioSelect}
        labels = {"rule_type": "Rule", "reason": "Reason (optional)"}
        help_texts = {
            "scope": "Whose SMS the rule covers.",
            "supplier": "Everything this supplier sends us.",
            "client": "Everything going to this client (all their numbers).",
            "customer": "Everything this customer sends us to route to vendors.",
            "billing_group": "Every number in this range, whichever client has it.",
            "rule_type": "What to stop. The line under it says what the choice does.",
            "value": "The sender, number, prefix, words or hourly limit the rule checks for.",
            "reason": "A note for your team, e.g. \"Spam complaints from Acme\". Shown in the rule list.",
        }

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.fields["billing_group"].empty_label = "Choose billing group"
        self.fields["billing_group"].queryset = self.fields["billing_group"].queryset.select_related("supplier")
        self.fields["value"].widget.attrs["placeholder"] = "Sender ID, number, prefix or a number of SMS"

    def clean(self):
        d = super().clean()
        scope, kind, value = d.get("scope"), d.get("rule_type"), (d.get("value") or "").strip()
        need = {BlockRule.SUPPLIER: "supplier", BlockRule.CLIENT: "client", BlockRule.GROUP: "billing_group",
                BlockRule.CUSTOMER: "customer"}.get(scope)
        if need and not d.get(need):
            self.add_error(need, "Choose which one this rule applies to.")
        if kind == BlockRule.LIMIT and not value.isdigit():
            self.add_error("value", "For a limit, enter how many SMS one number may receive per hour, e.g. 20.")
        if kind in (BlockRule.NUMBER, BlockRule.PREFIX):
            value = value.replace(" ", "").lstrip("+")
            if not value.isdigit():
                self.add_error("value", "Numbers and prefixes are digits in international format, e.g. 447700900.")
        d["value"] = value
        return d

    def save(self, commit=True):
        r = super().save(commit=False)
        d = self.cleaned_data
        r.account = {BlockRule.SUPPLIER: d.get("supplier"), BlockRule.CLIENT: d.get("client"),
                     BlockRule.CUSTOMER: d.get("customer")}.get(r.scope)
        if r.scope != BlockRule.GROUP:
            r.billing_group = None
        if commit:
            r.save()
        return r


@require("sms")
def block_rules(request):
    form = BlockRuleForm(request.POST or None, initial={"scope": request.GET.get("scope") or BlockRule.ALL})
    if request.method == "POST":
        if request.POST.get("delete"):
            BlockRule.objects.filter(pk=request.POST["delete"]).delete()
            messages.success(request, "Rule removed.")
            return redirect(request.get_full_path())
        if form.is_valid():
            r = form.save()
            log(request.user, "block_rule.add", r)
            messages.success(request, f"Added rule: {r} ({r.target_label()}).")
            return redirect(request.get_full_path())
    since = timezone.now() - timedelta(days=30)
    rules = BlockRule.objects.select_related("account", "billing_group").annotate(
        n_hits=Count("hits", filter=Q(hits__received_at__gte=since)))
    scope = request.GET.get("scope")
    if scope in dict(BlockRule.SCOPES):
        rules = rules.filter(scope=scope)
    counts = dict(BlockRule.objects.values_list("scope").annotate(n=Count("pk")))
    blocked = Message.objects.filter(status=Message.BLOCKED, received_at__gte=since).count()
    return render(request, "sms/block_rules.html", {
        "form": form, "rules": rules, "nav": "blocking", "scope": scope, "scopes": BlockRule.SCOPES,
        "counts": counts, "total": sum(counts.values()), "blocked_30d": blocked})


def _int(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


@machine_endpoint
@csrf_exempt
@require_POST
def ingest_jasmin(request):
    """Jasmin HTTP client connector posts every inbound (MO) SMS here.

    Jasmin sends form fields: id, from, to, origin-connector, priority, coding, validity,
    content (or binary). We add `token` (shared secret) and, for SMPP-server traffic,
    `smpp_user` through the connector URL's query string.
    """
    token = request.GET.get("token", "") or request.POST.get("token", "")
    if not hmac.compare_digest(token, settings.INGEST_TOKEN):
        return HttpResponseForbidden("bad token")
    p = request.POST
    body = p.get("content", "")
    if p.get("binary"):
        # Jasmin posts the SMS's raw bytes as `content` and the same bytes in hex as `binary`. Raw UCS-2
        # (Arabic, Chinese, emoji...) read as a form field turns into garbage, so always decode `binary`
        # with the message's own coding: the same reading as our own SMPP server, incl. mislabelled UTF-8.
        try:
            from .smpp_server import decode_text
            body = decode_text(bytes.fromhex(p["binary"]), jasmin_coding(p.get("coding")), 0)
        except ValueError:
            body = body or p["binary"]
    body = body.replace("\0", "")  # the database can't store NUL; never lose the SMS over it
    routing.receive(channel="jasmin", jasmin_id=p.get("id", ""),
                    source=p.get("from", ""), destination=p.get("to", ""), body=body,
                    origin_connector=p.get("origin-connector", ""), smpp_username=request.GET.get("smpp_user", ""),
                    source_ton=_int(p.get("source_addr_ton")), source_npi=_int(p.get("source_addr_npi")),
                    dest_ton=_int(p.get("dest_addr_ton")), dest_npi=_int(p.get("dest_addr_npi")))
    # Jasmin treats the exact body "ACK/Jasmin" as delivered.
    return HttpResponse("ACK/Jasmin")


def jasmin_coding(value):
    """Jasmin 0.11 posts `coding` as the raw data_coding byte (e.g. "\x08" for UCS-2), not as digits.
    Read either, so Unicode SMS from binds we make are decoded instead of stored as raw bytes."""
    value = value or ""
    if value.isdigit():
        return int(value)
    if len(value) == 1:
        return ord(value)
    return 0


def _client_ip(request):
    from core.security import client_ip
    return client_ip(request) or ""


@machine_endpoint
@csrf_exempt
def api_inbound(request):
    """A supplier's HTTP bind: they send SMS for our numbers here instead of over SMPP.

    GET or POST /api/sms/inbound/ with key (or header X-Api-Key), to, from, message.
    Also accepted: msisdn/destination for to, sender/source for from, text/content for message.
    Answers JSON {"status": "ok", "id": "<uuid>"}.
    """
    from crm.models import HttpUser
    p = request.POST if request.method == "POST" else request.GET
    key = request.headers.get("X-Api-Key") or p.get("key", "")
    user = HttpUser.objects.select_related("account").filter(api_key=key, enabled=True).first() if key else None
    if not user:
        return JsonResponse({"status": "error", "error": "invalid key"}, status=403)
    if not user.allows(_client_ip(request)):
        return JsonResponse({"status": "error", "error": "IP not allowed"}, status=403)

    def first(*names):
        return next((p[n] for n in names if p.get(n)), "")

    to, frm, text = first("to", "msisdn", "destination"), first("from", "sender", "source"), first(
        "message", "text", "content")
    if not to or not text:
        return JsonResponse({"status": "error", "error": "to and message are required"}, status=400)
    for name, value, field in (("to", to, "destination"), ("from", frm, "source")):
        limit = Message._meta.get_field(field).max_length
        if len(value) > limit:
            return JsonResponse({"status": "error", "error": f"{name} must be at most {limit} characters"},
                                status=400)
    msg = routing.receive(source=frm, destination=to, body=text, http_user=user, channel="http")
    type(user).objects.filter(pk=user.pk).update(last_used=msg.received_at)
    if msg.supplier_code != routing.ACCEPTED["http"]:
        body = {"status": "error", "error": "number not on our list"}
        if msg.pk:
            body["id"] = str(msg.uuid)
        return JsonResponse(body, status=int(msg.supplier_code.partition(":")[2]))
    return JsonResponse({"status": "ok", "id": str(msg.uuid), "routed": msg.client_id is not None})


@require("money")
def supplier_traffic(request):
    """Everything Suppliers send us, with filters for each stream: Our numbers / Wholesale (sms/traffic.py)."""
    from core.periods import rolling
    from . import traffic
    per = rolling(request.GET)
    suppliers = Account.objects.filter(is_supplier=True).order_by("title")
    try:
        supplier = suppliers.filter(pk=as_id(request.GET.get("supplier")) or 0).first()
    except ValueError:
        supplier = None
    stream = request.GET.get("stream", traffic.ALL)
    stream = stream if stream in traffic.SHOWS else traffic.ALL
    channel = request.GET.get("channel", "sms")
    channel = channel if channel in ("sms", "voice") else "sms"
    d = traffic.summary(per.start, per.end, supplier.pk if supplier else None, stream, channel)
    return render(request, "sms/supplier_traffic.html", {
        "nav": "supplier_traffic", "per": per, "d": d, "suppliers": suppliers, "supplier": supplier,
        "stream": stream, "streams": traffic.STREAMS, "channel": channel, "channels": traffic.CHANNELS,
        "stream_note": {k: h for k, _, h in traffic.STREAMS}[stream]})
