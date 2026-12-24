"""traffic_breakdown: the look-up that lets the assistant see patterns instead of single records.

"Why are Ardent's SMS failing?" needs counts by error code, Client, country and hour, not 25 raw records.
This groups outbound SMS, inbound SMS (to our numbers) or calls by one or two dimensions, with filters, and
gives each group's volume and quality (delivered %, ASR, ACD, PDD). Each code's meaning is sent once.

Read-only, inside the asker's portal (core.tenancy), and narrowed to the login: client logins only see their
own traffic and never the other side of the hop; team members need the section for that kind of traffic.
"""
from datetime import timedelta

from django.db.models import Avg, Count, Q, Sum
from django.db.models.functions import ExtractHour, TruncDate

from .tools import ToolError, _code, _window

MAX_GROUPS = 30

# what: {dimension: (field to group by, label)}. "supplier" is who sends the traffic to us, "client" who we
# pass it to. Client logins never get the other side's dimension (see _dimensions).
DIMENSIONS = {
    "outbound_sms": {
        "supplier": ("customer_id", "Supplier"), "client": ("vendor_id", "Client"),
        "country": ("country_id", "Country"), "network": ("network_id", "Network"),
        "status": ("status", "Status"), "receipt": ("stat", "Receipt stat"), "error": ("err", "Receipt err"),
        "our_answer": ("answer_code", "Our answer to the Supplier"),
        "client_answer": ("vendor_code", "Client's answer to us"), "sender": ("source", "Sender"),
    },
    "inbound_sms": {
        "supplier": ("supplier_id", "Supplier"), "client": ("client_id", "Client"), "status": ("status", "Status"),
        "client_answer": ("client_code", "Client's answer to us"),
        "our_answer": ("supplier_code", "Our answer to the Supplier"), "sender": ("source", "Sender"),
    },
    "calls": {
        "supplier": ("supplier_id", "Supplier"), "client": ("client_id", "Client"), "country": ("country_id", "Country"),
        "hangup": ("hangup_cause", "Hang-up cause"), "sip": ("sip_code", "SIP answer"),
    },
}
TIME_DIMENSIONS = {"hour": "Hour of day (portal time)", "day": "Day"}
CODE_PREFIX = {"error": "err:", "receipt": "stat:", "sip": "sip:"}  # stored without the prefix
SECTION = {"outbound_sms": "wholesale", "inbound_sms": "sms", "calls": "voice"}


def _dimensions(ctx, what):
    dims = dict(DIMENSIONS[what])
    if ctx.is_client:
        # A client login is the Supplier on outbound SMS and the Client on inbound SMS and calls: never show
        # the far side of the hop (other Suppliers, our Clients and their codes).
        hide = {"client", "client_answer", "network"} if what == "outbound_sms" else {"supplier", "our_answer"}
        for k in hide:
            dims.pop(k, None)
    return dims


def _queryset(ctx, what):
    if what == "outbound_sms":
        from wholesale.models import OutboundMessage as M
        qs, when = M.objects.filter(test=False), "created_at"
        if ctx.is_client:
            qs = qs.filter(customer=ctx.client)
    elif what == "inbound_sms":
        from sms.models import Message as M
        qs, when = M.objects.all(), "received_at"
        if ctx.is_client:
            qs = qs.filter(client=ctx.client)
    else:
        from voice.models import Call as M
        qs, when = M.objects.all(), "start_stamp"
        if ctx.is_client:
            qs = qs.filter(client=ctx.client)
    if not ctx.is_client and not ctx.can(SECTION[what]):
        raise ToolError(f"This login doesn't have the section for {what.replace('_', ' ')}.")
    return qs, when


def _country(value):
    from core.models import Country
    c = str(value).strip().lstrip("+")
    hit = (Country.objects.filter(iso2__iexact=c).first() or Country.objects.filter(name__iexact=c).first()
           or (c.isdigit() and Country.objects.filter(dial_code=c).order_by("pk").first())
           or Country.objects.filter(name__icontains=c).first())
    if not hit:
        raise ToolError(f"No country matches {value!r}. Use a name, a two-letter code or a dial code.")
    return hit


def _metrics(what):
    if what == "outbound_sms":
        from wholesale.models import OutboundMessage as M
        final = [M.DELIVERED, M.UNDELIVERED, M.EXPIRED, M.REJECTED, M.UNKNOWN]
        return {"messages": Count("pk"),
                "delivered": Count("pk", filter=Q(status=M.DELIVERED)),
                "final": Count("pk", filter=Q(status__in=final)),
                "refused_by_us": Count("pk", filter=Q(status=M.REFUSED)),
                "waiting_for_receipt": Count("pk", filter=Q(status__in=[M.QUEUED, M.SUBMITTED])),
                "no_receipt_in_time": Count("pk", filter=Q(no_receipt=True))}
    if what == "inbound_sms":
        from sms.models import Message as M
        return {"messages": Count("pk"), "forwarded": Count("pk", filter=Q(status=M.FORWARDED)),
                "forward_failed": Count("pk", filter=Q(status=M.FAILED)),
                "blocked": Count("pk", filter=Q(status=M.BLOCKED)),
                "no_route": Count("pk", filter=Q(status=M.NO_ROUTE))}
    return {"calls": Count("pk"), "answered": Count("pk", filter=Q(billsec__gt=0)),
            "answered_seconds": Sum("billsec"), "billable_seconds": Sum("billable_seconds"),
            "avg_pdd_ms": Avg("pdd_ms")}


def _finish(what, row):
    """Rates from the raw counts, rounded for reading."""
    out = {k: v for k, v in row.items() if v is not None}
    if what == "outbound_sms":
        final = out.pop("final", 0)
        out["delivered_pct"] = round(out["delivered"] / final * 100, 1) if final else None
    elif what == "calls":
        n, ans = out.get("calls", 0), out.get("answered", 0)
        out["asr_pct"] = round(ans / n * 100, 1) if n else None
        out["acd_seconds"] = round((out.get("answered_seconds") or 0) / ans, 1) if ans else None
        out["billable_minutes"] = round((out.pop("billable_seconds", 0) or 0) / 60, 1)
        out.pop("answered_seconds", None)
        if out.get("avg_pdd_ms") is not None:
            out["avg_pdd_ms"] = round(out["avg_pdd_ms"])
    return out


def _mask_sender(v):
    s = str(v or "")
    digits = sum(ch.isdigit() for ch in s)
    if digits >= 7 and digits == len(s.lstrip("+")):
        return s[:4] + "*" * (len(s) - 6) + s[-2:]  # a person's number: country and a hint only
    return s


def _names(dim, values, what):
    """Readable names for id dimensions."""
    ids = [v for v in values if v]
    if dim in ("supplier", "client"):
        from crm.models import Account
        return {a.pk: a.title for a in Account.objects.filter(pk__in=ids)}
    if dim == "country":
        from core.models import Country
        return {c.pk: c.name for c in Country.objects.filter(pk__in=ids)}
    if dim == "network":
        from wholesale.models import Network
        return {n.pk: str(n) for n in Network.objects.filter(pk__in=ids)}
    if dim == "status":
        if what == "outbound_sms":
            from wholesale.models import OutboundMessage as M
        else:
            from sms.models import Message as M
        return dict(M.STATUSES)
    return {}


def traffic_breakdown(ctx, what="outbound_sms", by=None, supplier_id=None, client_id=None, country=None,
                      status=None, code=None, days=7, date_from=None, date_to=None):
    if what not in DIMENSIONS:
        raise ToolError("what: outbound_sms, inbound_sms or calls.")
    qs, when = _queryset(ctx, what)
    dims = _dimensions(ctx, what)
    by = [by] if isinstance(by, str) else list(by or [])
    if not by:
        by = ["status"] if what != "calls" else ["hangup"]
    if len(by) > 2:
        raise ToolError("Group by at most two things at once (e.g. ['client', 'error']).")
    bad = [b for b in by if b not in dims and b not in TIME_DIMENSIONS]
    if bad:
        raise ToolError(f"Can't group {what} by {', '.join(bad)}. Choose from: "
                        f"{', '.join(list(dims) + list(TIME_DIMENSIONS))}.")

    days, end, label = _window(ctx, days, date_from, date_to)
    start = end - timedelta(days=days)
    qs = qs.filter(**{f"{when}__gte": start, f"{when}__lt": end})
    filters = {}
    if supplier_id and "supplier" in dims:
        qs = qs.filter(**{dims["supplier"][0]: supplier_id})
        filters["supplier_id"] = supplier_id
    if client_id and "client" in dims:
        qs = qs.filter(**{dims["client"][0]: client_id})
        filters["client_id"] = client_id
    if country:
        if "country" not in DIMENSIONS[what]:
            raise ToolError(f"{what.replace('_', ' ')} has no country to filter on.")
        c = _country(country)
        qs = qs.filter(country_id=c.pk)
        filters["country"] = c.name
    if status:
        qs = qs.filter(status=status)
        filters["status"] = status
    if code:
        # One exact code, as the record pages and look-ups write it (err:001, stat:UNDELIV, smpp:0x0B, sip:503).
        key = str(code).strip()
        prefix, _, val = key.partition(":")
        field = {"err": "err", "stat": "stat", "sip": "sip_code", "q850": "hangup_cause_q850"}.get(prefix)
        if what != "calls" and prefix in ("smpp", "http"):
            q = Q(answer_code=key) | Q(vendor_code=key) if what == "outbound_sms" else Q(client_code=key) | Q(supplier_code=key)
            qs = qs.filter(q)
        elif field and (what == "outbound_sms" or prefix in ("sip", "q850")) and val:
            qs = qs.filter(**{field: int(val) if field in ("sip_code", "hangup_cause_q850") and val.isdigit() else val})
        else:
            raise ToolError("code: an exact key such as err:001, stat:UNDELIV, smpp:0x0B, sip:503 or q850:17.")
        filters["code"] = key

    keys = []
    for b in by:
        if b == "hour":
            qs = qs.annotate(_hour=ExtractHour(when))
            keys.append("_hour")
        elif b == "day":
            qs = qs.annotate(_day=TruncDate(when))
            keys.append("_day")
        else:
            keys.append(dims[b][0])
    metrics = _metrics(what)
    count_key = "calls" if what == "calls" else "messages"
    total = _finish(what, qs.order_by().aggregate(**metrics))
    grouped = list(qs.order_by().values(*keys).annotate(**metrics))
    order = (lambda r: tuple(r[k] is None for k in keys) + tuple(r[k] or 0 for k in keys)) \
        if all(b in TIME_DIMENSIONS for b in by) else (lambda r: -r[count_key])
    grouped.sort(key=order)

    names = {b: _names(b, [r[k] for r in grouped], what) for b, k in zip(by, keys)}
    meanings = {}
    rows = []
    for r in grouped[:MAX_GROUPS]:
        row = {}
        for b, k in zip(by, keys):
            v = r.pop(k)
            if b in ("supplier", "client", "country", "network"):
                row[b] = names[b].get(v) or ("none" if v is None else f"#{v}")
                if v:
                    row[f"{b}_id"] = v
            elif b == "status":
                row[b] = names[b].get(v, v)
            elif b == "day":
                row[b] = str(v)
            elif b == "hour":
                row[b] = f"{v:02d}:00" if v is not None else None
            elif b == "sender":
                row[b] = _mask_sender(v)
            elif b == "hangup":
                row[b] = v or "none"
            else:  # a status code
                if v in (None, ""):
                    row[b] = "none"
                else:
                    key = f"{CODE_PREFIX.get(b, '')}{v}"
                    c = _code(key)
                    row[b] = c["label"] if c else key
                    if c:
                        meanings[c["label"]] = {"code": c["code"], "meaning": c["meaning"],
                                                "retry_may_help": c["retry_may_help"]}
        row.update(_finish(what, r))
        if total.get(count_key):
            row["share_pct"] = round(row[count_key] / total[count_key] * 100, 1)
        rows.append(row)

    return {"what": what, "period": label or f"last {days:g} days", "grouped_by": by, "filters": filters,
            "total": total, "groups": rows, "groups_total": len(grouped),
            **({"groups_not_shown": len(grouped) - MAX_GROUPS} if len(grouped) > MAX_GROUPS else {}),
            "code_meanings": meanings,
            "note": ("delivered_pct is delivered out of messages with a final receipt. Codes are exactly what each "
                     "side reported; err codes can mean different things on different Clients."
                     if what == "outbound_sms" else
                     "asr_pct = answered calls out of all calls; acd_seconds = average answered length."
                     if what == "calls" else "Inbound SMS = sent to our numbers and passed on to the Client."),
            "page": {"outbound_sms": "/wholesale/messages/", "inbound_sms": "/sms/records/",
                     "calls": "/voice/cdrs/"}[what]}


SCHEMA_BY = {"type": "array", "maxItems": 2,
             "items": {"type": "string",
                       "enum": sorted({d for dims in DIMENSIONS.values() for d in dims} | set(TIME_DIMENSIONS))},
             "description": "One or two things to group by, e.g. ['error'], ['client', 'error'], ['country', 'day']. "
                            "outbound_sms: supplier, client, country, network, status, receipt, error, our_answer, "
                            "client_answer, sender. inbound_sms: supplier, client, status, client_answer, our_answer, "
                            "sender. calls: supplier, client, country, hangup, sip. Any: hour, day."}

DESCRIPTION = (
    "Counts and quality for a slice of traffic, grouped your way: outbound SMS (delivered %, refused, no receipt), "
    "SMS to our numbers (forwarded, failed, blocked) or calls (ASR, ACD, PDD, minutes). Filter by Supplier, Client, "
    "country, status, an exact code and dates; group by one or two of Supplier, Client, country, network, status, "
    "receipt stat/err, either side's answer code, sender, hang-up cause, SIP code, hour or day. Start every 'why' "
    "or 'what changed' question here: it shows the pattern across all records, then use the find_ look-ups for "
    "example records. Each code's meaning comes once in code_meanings.")
