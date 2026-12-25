import json
import re

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db import IntegrityError
from django.db.models import Avg, Count, F, Q, Sum
from django.http import HttpResponse, HttpResponseBadRequest, HttpResponseForbidden
from django.shortcuts import render
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from core import ingest_token
from core.access import machine_endpoint, client_account, portal_view, require
from core import headfilters
from core.csvstream import csv_download
from core.params import filter_id
from crm.models import Account
from sms.views import _date_range
from .billing import from_freeswitch_json, record_call
from .models import Call

CDR_COLUMNS = ["start_stamp", "end_stamp", "duration", "billsec", "billable_seconds", "pdd_ms", "number_called",
               "caller_id", "cnam", "billing_group", "supplier", "client", "service", "hangup_cause",
               "hangup_cause_q850", "proto_specific_cause", "sip_hangup_disposition", "sip_code", "mos_in", "from_ip",
               "remote_media_ip", "invalid_reason", "rate_in", "rate_out", "due_in", "due_out"]
TARGET_MIN_CALLS = 20


def _filtered(request):
    f = request.GET
    start, end = _date_range(f)
    qs = Call.objects.filter(start_stamp__range=(start, end)).select_related("supplier", "client", "billing_group__supplier")
    acc = client_account(request.user)
    if acc:
        qs = qs.filter(client=acc)
    if f.get("supplier"):
        qs = filter_id(qs, "supplier_id", f["supplier"])
    if f.get("client"):
        qs = filter_id(qs, "client_id", f["client"])
    if f.get("number"):
        qs = qs.filter(number_called__contains=f["number"].lstrip("+"))
    if f.get("caller"):
        qs = qs.filter(caller_id__contains=f["caller"])
    if f.get("refused") == "1":
        from .attention import refused_calls
        qs = refused_calls(qs)
        if f.get("range_end"):
            qs = qs.filter(start_stamp__lt=end)  # dashboard windows exclude their end
    if f.get("connected") == "1":
        qs = qs.filter(billsec__gt=0)
    elif f.get("connected") == "0":
        qs = qs.filter(billsec=0)
    cause = f.get("cause", "")
    if cause.startswith("q850:") and cause[5:].isdigit():
        n = int(cause[5:])
        q = Q(hangup_cause_q850=n)
        if n == 16:  # answered calls the switch sent without a cause are normal clearing too
            q |= Q(hangup_cause="", hangup_cause_q850__isnull=True, billsec__gt=0)
        qs = qs.filter(q)
    elif cause.startswith("fs:"):
        qs = qs.filter(hangup_cause=cause[3:])
    if f.get("invalid") == "1":
        qs = qs.exclude(invalid_reason="")
    elif f.get("invalid") == "0":
        qs = qs.filter(invalid_reason="")
    sip = (f.get("sip") or "").removeprefix("sip:")
    if sip.isdigit():
        qs = qs.filter(sip_code=int(sip))
    return qs, start, end


def cause_breakdown(qs):
    """Hang-up causes and SIP answers in these calls: two lists of (Code, count, %)."""
    from core.codes import breakdown, hangup_key
    causes = breakdown(
        (hangup_key(r["hangup_cause"] or ("NORMAL_CLEARING" if r["answered"] else ""), r["hangup_cause_q850"]), r["n"])
        for r in qs.values("hangup_cause", "hangup_cause_q850").annotate(
            n=Count("pk"), answered=Count("pk", filter=Q(billsec__gt=0))))
    sips = breakdown((f"sip:{s}", n) for s, n in qs.exclude(sip_code__isnull=True).values_list("sip_code")
                     .annotate(n=Count("pk")).values_list("sip_code", "n"))
    return causes, sips


def _without(request, *keys):
    g = request.GET.copy()
    for k in keys:
        g.pop(k, None)
    return type("R", (), {"GET": g, "user": request.user})()


@portal_view("voice")
def cdrs(request):
    qs, start, end = _filtered(request)
    is_client = bool(client_account(request.user))
    if request.GET.get("export") == "csv":
        from core.access import can
        money = is_client or can(request.user, "money")
        cols = [c for c in CDR_COLUMNS if not (is_client and c in ("rate_in", "due_in", "supplier", "from_ip"))
                and (money or c not in ("rate_in", "rate_out", "due_in", "due_out"))]
        return csv_download(f"cdrs-{start:%Y%m%d}-{end:%Y%m%d}.csv", cols,
                            ([getattr(c, k) if getattr(c, k) is not None else "" for k in cols]
                             for c in qs.iterator(chunk_size=5000)))
    totals = qs.aggregate(calls=Count("pk"), connected=Count("pk", filter=Q(billsec__gt=0)),
                          secs=Sum("billable_seconds"), due_in=Sum("due_in"), due_out=Sum("due_out"))
    page = Paginator(qs, 50).get_page(request.GET.get("page"))
    causes, sips = cause_breakdown(_filtered(_without(request, "cause", "sip"))[0])
    return render(request, "voice/cdrs.html", {
        "causes": causes, "sips": sips, "hb": headfilters.build(request, _cdr_head_filters(is_client, causes, sips),
                                                                 date_col="start"),
        "page": page, "f": request.GET, "totals": totals, "nav": "cdrs", "is_client": is_client,
        "minutes": (totals["secs"] or 0) / 60,
        "date_range": f"{start.astimezone():%Y-%m-%d %H:%M} - {end.astimezone():%Y-%m-%d %H:%M}"})


def _cdr_head_filters(is_client, causes, sips):
    """Call records: the filters that open from each column header (core/headfilters.py)."""
    def coded(rows):
        return [(c.key, f"{c.label} ({n:,})", c.tip) for c, n, _ in rows]
    by_col = {
        "number_called": [("number", "Number contains", "text", None)],
        "caller_id": [("caller", "Caller ID contains", "text", None)],
        "cause": [("connected", "Answered", "select", [("1", "Connected", "The call was answered."),
                                                       ("0", "Not connected", "The call never got answered.")]),
                  ("refused", "Refusals", "select", [("1", "Refused or could not connect",
                                                      "Calls we refused, or carried on without a Client connecting.")]),
                  ("cause", "Hang-up cause", "select", coded(causes)),
                  ("sip", "SIP answer", "select", coded(sips))],
    }
    if not is_client:
        by_col["number_called"].append((
            "invalid", "Invalid numbers", "select",
            [("1", "Only invalid numbers", "A Supplier's test calls to numbers that aren't real numbers, answered with "
                                           "that country's message and billed to them."),
             ("0", "Leave them out", "Every call except the ones to invalid numbers.")]))
        by_col["supplier"] = [("supplier", "Supplier", "list",
                               [(str(a.pk), str(a), "") for a in Account.objects.filter(is_supplier=True).order_by("title")])]
        by_col["client"] = [("client", "Client", "list",
                             [(str(a.pk), str(a), "") for a in Account.objects.filter(is_client=True).order_by("title")])]
    return by_col


@require("voice", "money")
def margins(request):
    """Where calls make and lose money, by route, company and product. Read-only."""
    from core.periods import rolling
    from . import profit
    per = rolling(request.GET)
    d = profit.summary(per.days, now=per.end, start=per.start, label=per.label if per.custom else None,
                       currency=request.GET.get("cur", "").upper()[:3] or None)
    return render(request, "voice/margins.html", {"nav": "voice_margins", "per": per, "d": d})


@require("money")
def stats(request):
    qs, start, end = _filtered(request)
    by = request.GET.get("by", "supplier_client")
    if by not in ("supplier_client", "supplier", "client", "group", "day"):
        by = "supplier_client"
    fields = {"supplier_client": ["supplier__title", "client__title", "payment_terms", "currency"],
              "supplier": ["supplier__title", "currency"], "client": ["client__title", "currency"],
              "group": ["billing_group__title", "supplier__title", "currency", "billing_group__acd",
                        "billing_group__asr"],
              "day": ["start_stamp__date", "currency"]}[by]
    rows = list(qs.values(*fields).annotate(
        calls=Count("pk"), connected=Count("pk", filter=Q(billsec__gt=0)), secs=Sum("billable_seconds"),
        acd=Avg("billsec", filter=Q(billsec__gt=0)), due_in=Sum("due_in"), due_out=Sum("due_out"),
    ).annotate(margin=F("due_in") - F("due_out")).order_by(*fields))
    for r in rows:
        r["minutes"] = (r["secs"] or 0) / 60
        r["asr"] = (r["connected"] / r["calls"] * 100) if r["calls"] else 0
        r["pct"] = (r["margin"] / r["due_in"] * 100) if r["due_in"] else 0
        # Optional targets on the billing group, checked once there are enough calls to mean something.
        enough = r["calls"] >= TARGET_MIN_CALLS
        r["asr_low"] = enough and r.get("billing_group__asr") is not None and r["asr"] < r["billing_group__asr"]
        r["acd_low"] = (enough and r.get("billing_group__acd") is not None and r["connected"]
                        and (r["acd"] or 0) < r["billing_group__acd"])
    causes, sips = cause_breakdown(qs)
    from core.access import client_account
    from sms.refusals import totals
    sent_back = None if client_account(request.user) else totals("voice", start, end)
    return render(request, "voice/stats.html", {
        "rows": rows, "by": by, "nav": "voicestats", "causes": causes, "sips": sips, "f": request.GET,
        "sent_back": sent_back,
        "date_range": f"{start.astimezone():%Y-%m-%d %H:%M} - {end.astimezone():%Y-%m-%d %H:%M}"})


def _valid_call_id(value):
    # Validate the original value. Truncating or stripping it could target a different call.
    return isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9._:-]{1,64}", value) is not None


@machine_endpoint
@csrf_exempt
@require_POST
def ingest_freeswitch(request):
    """Accept CDRs from mod_json_cdr and the retry loop, including older senders during rollout."""
    auth = request.headers.get("Authorization", "")
    valid = ingest_token.basic_accepted(auth) if auth else ingest_token.accepted(request.GET.get("token", ""))
    if not valid:
        return HttpResponseForbidden("bad token")
    raw = request.body
    if raw.startswith(b"cdr="):  # mod_json_cdr can send form-encoded
        from urllib.parse import unquote_plus
        raw = unquote_plus(raw[4:].decode()).encode()
    try:
        cdr = json.loads(raw)
        if isinstance(cdr, dict) and isinstance(cdr.get("variables"), dict):
            if "uuid" in cdr["variables"] and not _valid_call_id(cdr["variables"]["uuid"]):
                return HttpResponseBadRequest("invalid uuid")
        data = from_freeswitch_json(cdr)
    except (ValueError, KeyError) as e:
        return HttpResponseBadRequest(f"bad cdr: {e}")
    if not _valid_call_id(data["uuid"]) or not data["start"]:
        return HttpResponseBadRequest("missing uuid or start time")
    from routetests.service import take_cdr
    if take_cdr(data):  # a "Place test call" from the portal: kept with the test, not in Call records
        return HttpResponse("ok")
    if not Call.objects.filter(uuid=data["uuid"]).exists():  # FreeSWITCH may retry
        try:
            record_call(**data)
        except IntegrityError as exc:
            # record_call's atomic block has rolled back. Only acknowledge a competing
            # insert on the globally unique Call.uuid, never another constraint failure.
            cause = exc.__cause__
            diag = getattr(cause, "diag", None)
            if (getattr(cause, "sqlstate", None) != "23505"
                    or getattr(diag, "constraint_name", None) != "voice_call_uuid_key"
                    or not Call.unscoped.filter(uuid=data["uuid"]).exists()):
                raise
    return HttpResponse("ok")


def _token_ok(request):
    return ingest_token.accepted(request.GET.get("token", "") or request.POST.get("token", ""))


@machine_endpoint
@csrf_exempt
def route_call(request):
    """The voice switch asks at the start of each call: take it, and where to send it?

    GET or POST ?token=INGEST_TOKEN&uuid=<call id>&to=<dialled>&from=<caller id>&ip=<signalling IP>
    Answers JSON: {"action": "allow", "targets": [...], "bridge": "sofia/external/...|..."} or
    {"action": "reject", "reason": "...", "sip_code": 403}. See voice/routing.py."""
    from django.http import JsonResponse

    from .routing import authorise
    if not _token_ok(request):
        return HttpResponseForbidden("bad token")
    q = request.POST if request.method == "POST" else request.GET
    if not q.get("to"):
        return HttpResponseBadRequest("to is required")
    if not _valid_call_id(q.get("uuid")):
        return JsonResponse({"action": "reject", "reason": "Invalid call ID", "sip_code": 503})
    d = authorise(uuid=q["uuid"], to=q["to"], caller=q.get("from", ""), from_ip=q.get("ip", "").strip())
    return JsonResponse(d.as_dict())


@machine_endpoint
@csrf_exempt
@require_POST
def freeswitch_dialplan(request):
    """FreeSWITCH (mod_xml_curl) asks here at the start of every call. Same rules as route_call,
    answered as a FreeSWITCH dialplan: bridge to the client, or refuse with a SIP code. See
    voice/dialplan.py and deploy/freeswitch/."""
    from .dialplan import _actions, answer, call_details, document
    if not _token_ok(request):
        return HttpResponseForbidden("bad token")
    post = request.POST
    context = call_details(post)["context"]
    if post.get("section", "dialplan") == "dialplan" and context in ("public", "ivr"):
        raw_id = post.get("Unique-ID") or post.get("Channel-Call-UUID") or post.get("variable_uuid")
        if not _valid_call_id(raw_id):
            refusal = _actions(("set", "switch_sip_code=503"),
                               ("set", "disable_q850_reason=true"),
                               ("set", "sip_rh_Reason=Q.850;cause=34"),
                               ("respond", "503 Service Unavailable"))
            return HttpResponse(document(context, refusal), content_type="text/xml")
    return HttpResponse(answer(post), content_type="text/xml")


@machine_endpoint
@csrf_exempt
@require_POST
def call_ended(request):
    """The voice switch tells us a call hung up (?token=...&uuid=...), so it stops counting
    towards max concurrent calls. The CDR arriving does the same."""
    from .routing import hangup
    if not _token_ok(request):
        return HttpResponseForbidden("bad token")
    call_id = request.POST.get("uuid", request.GET.get("uuid"))
    if not _valid_call_id(call_id):
        return HttpResponseBadRequest("invalid uuid")
    hangup(call_id)
    return HttpResponse("ok")
