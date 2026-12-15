"""The setup API (/api/v1/): a portal's own systems create and update its setup over REST.

Everything goes through the same code as the portal:

* Creating and updating (POST / PUT on a resource) runs the batch import engine (imports/), with
  every rule Import data has: SMPP limits, unique login names, IP lists, countries, currencies,
  portal isolation. It is all or nothing: one bad row and nothing is saved, and the answer lists
  every problem. Add ?check_only=true to see what would happen without saving anything.
* Single changes (switch a bind on or off, fix a password, change an IP lock, give a supplier a
  route plan...) go through the same ChangeRequest kinds as AI help and the Claude connector
  (assistant/changes.py), so they are logged, checked against the login's rights, and undoable
  from /help/changes/.

A key works as one team login: it sees and changes only what that login may, in that login's
portal. Bulk setup needs a key that works as the portal owner, the same rule as Import data.
Passwords are write-only: no answer ever contains one.
"""
import json
import time
from datetime import timedelta

from django.contrib.auth.decorators import login_not_required
from django.db.models import Count, Q
from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt

from assistant import changes as ch
from assistant import tools as at
from assistant.models import ChangeRequest
from assistant.tools import Ctx, ToolError
from connector import tools as ct
from core import tenancy
from core.access import is_owner, is_team
from core.iplock import ip_allowed
from core.models import log
from core.security import client_ip, login_ip_ok
from core.timezones import zone_of
from imports import engine
from imports import kinds as K
from imports.models import ImportBatch

from .models import SetupKey

VERSION = "v1"
MAX_LIMIT = 500
RATE = 10    # requests a second per key, on average
BURST = 20   # requests allowed in one go
VIA = "api"

# URL name -> import kind.
SLUGS = {"accounts": "accounts", "smpp-logins": "smpp_logins", "connections": "connections",
         "http-endpoints": "endpoints", "billing-groups": "billing_groups", "numbers": "numbers",
         "rates": "rates", "route-plans": "route_plans"}
SLUG_OF = {v: k for k, v in SLUGS.items()}

# Who may read each list: a section, or several (any one is enough).
READ_SECTIONS = {"accounts": ("customers", "money", "numbers", "wholesale"), "smpp-logins": ("customers",),
                 "connections": ("customers", "wholesale"), "http-endpoints": ("customers",),
                 "billing-groups": ("numbers",), "numbers": ("numbers",), "rates": ("wholesale",),
                 "route-plans": ("wholesale",)}


# --- Answers ----------------------------------------------------------------------------------

def _json(data, status=200, **headers):
    resp = JsonResponse(data, status=status, safe=False, json_dumps_params={"ensure_ascii": False, "default": str})
    for k, v in headers.items():
        resp[k.replace("_", "-")] = v
    return resp


def error(status, code, message, **extra):
    return _json({"error": {"code": code, "message": message, **extra}}, status)


class ApiError(Exception):
    def __init__(self, status, code, message, **extra):
        super().__init__(message)
        self.status, self.code, self.message, self.extra = status, code, message, extra


def _tool_error(e):
    msg = str(e)
    if msg.startswith(("No such", "Couldn't find", "That account isn't")):
        return ApiError(404, "not_found", msg)
    if "can't make that" in msg or "doesn't have" in msg or "isn't something this login" in msg:
        return ApiError(403, "forbidden", msg)
    return ApiError(400, "invalid", msg)


# --- Signing in -------------------------------------------------------------------------------

_buckets = {}  # per web process, like the send API's limit


def _throttled(key_id):
    now = time.monotonic()
    tokens, last = _buckets.get(key_id, (float(BURST), now))
    tokens = min(float(BURST), tokens + (now - last) * RATE)
    if tokens < 1:
        _buckets[key_id] = (tokens, now)
        return True
    _buckets[key_id] = (tokens - 1, now)
    return False


def _raw_key(request):
    auth = request.META.get("HTTP_AUTHORIZATION", "")
    if auth[:7].lower() == "bearer ":
        return auth[7:].strip()
    return request.META.get("HTTP_X_API_KEY", "").strip()


def _key_problem(key, ip):
    user = key.user
    p = getattr(user, "profile", None)
    if not user.is_active or not p or p.tenant_id != key.tenant_id or not is_team(user):
        return "The login this key works as no longer has access to this portal. Make a new key."
    if not key.tenant.active:
        return "This portal is suspended."
    if not ip_allowed(key.allowed_ips, ip):
        return f"This key doesn't work from {ip or 'this address'}. Add it to the key's allowed IPs."
    if p.allowed_ips and not login_ip_ok(user, ip):
        return (f"The login this key works as is locked to certain IP addresses, and {ip or 'this address'} isn't "
                "one of them.")
    return None


def endpoint(write=False):
    """Wraps an API view: checks the key, its IPs and rights, the rate limit, and opens its portal."""
    def deco(view):
        @csrf_exempt
        @login_not_required
        def wrapper(request, *a, **kw):
            raw = _raw_key(request)
            if not raw:
                return error(401, "unauthorized", "Send your setup API key as 'Authorization: Bearer ssk_...'.")
            key = SetupKey.find(raw)
            if not key:
                resp = error(401, "unauthorized", "That key isn't valid, or it was revoked.")
                resp["WWW-Authenticate"] = 'Bearer realm="setup-api"'
                return resp
            ip = client_ip(request)
            problem = _key_problem(key, ip)
            if problem:
                return error(403, "forbidden", problem)
            if _throttled(key.pk):
                return _json({"error": {"code": "rate_limited",
                                        "message": f"Too many requests: at most {RATE} a second per key."}}, 429,
                             Retry_After="1")
            changing = request.method in ("POST", "PUT", "PATCH", "DELETE")
            if changing and not key.can_change:
                return error(403, "read_only", "This key can only read. The portal owner can make a key that can "
                                               "make changes on the Setup API page.")
            now = timezone.now()
            if not key.last_used or now - key.last_used > timedelta(minutes=1) or key.last_ip != ip:
                SetupKey.objects.filter(pk=key.pk).update(last_used=now, last_ip=ip)
            with tenancy.use_tenant(key.tenant):
                zone = zone_of(key.tenant)
                if zone:
                    timezone.activate(zone)
                try:
                    ctx = Ctx(key.user)
                    ctx.key = key
                    request.api_key = key
                    return view(request, ctx, *a, **kw)
                except ApiError as e:
                    return error(e.status, e.code, e.message, **e.extra)
                except ToolError as e:
                    e2 = _tool_error(e)
                    return error(e2.status, e2.code, e2.message)
                finally:
                    timezone.deactivate()
        wrapper.setup_api = True
        return wrapper
    return deco


def _need(ctx, *any_of):
    if not any(ctx.can(s) for s in any_of):
        names = " or ".join(any_of)
        raise ApiError(403, "forbidden", f"The login this key works as doesn't have the {names} area.")


def _body(request):
    try:
        return json.loads(request.body or b"null")
    except (ValueError, UnicodeDecodeError):
        raise ApiError(400, "bad_json", "The body must be JSON (Content-Type: application/json).")


def _flag(request, body, name):
    v = request.GET.get(name)
    if v is None and isinstance(body, dict):
        v = body.get(name)
    return str(v).lower() in ("1", "true", "yes", "on")


def _int(request, name, default=None, low=0, high=None):
    v = request.GET.get(name)
    if v in (None, ""):
        return default
    try:
        n = int(v)
    except ValueError:
        raise ApiError(400, "invalid", f"{name} must be a whole number.")
    if n < low or (high is not None and n > high):
        raise ApiError(400, "invalid", f"{name} must be from {low}{f' to {high}' if high else ' up'}.")
    return n


def _page(request, qs, row):
    limit = _int(request, "limit", 100, 1, MAX_LIMIT)
    offset = _int(request, "offset", 0, 0)
    total = qs.count()
    return {"data": [row(x) for x in qs[offset:offset + limit]], "total": total, "limit": limit, "offset": offset}


# --- Reading ----------------------------------------------------------------------------------

def _account_row(a):
    return {"id": a.pk, "name": a.title,
            "type": "Both" if a.is_supplier and a.is_client else ("Supplier" if a.is_supplier else "Client"),
            "currency": a.currency.code if a.currency_id else None,
            "payment_terms": a.payment_terms.title if a.payment_terms_id else None,
            "billing_email": a.billing_email or None, "billing_time_zone": a.billing_time_zone,
            "vat_rate": str(a.vat_rate) if a.vat_rate is not None else None, "active": a.active,
            "sends_us_outbound_sms": hasattr(a, "wholesale_customer"),
            "takes_our_outbound_sms": hasattr(a, "wholesale_vendor")}


def _list_accounts(request, ctx):
    from crm.models import Account
    qs = Account.objects.select_related("currency", "payment_terms", "wholesale_customer", "wholesale_vendor")
    q = request.GET.get("q", "").strip()
    if q:
        qs = qs.filter(title__icontains=q)
    t = request.GET.get("type", "").lower()
    if t == "supplier":
        qs = qs.filter(is_supplier=True)
    elif t == "client":
        qs = qs.filter(is_client=True)
    return _page(request, qs.order_by("title"), _account_row)


BIND_TYPES = {"smpp-logins": ["smpp_user"], "http-endpoints": ["http_endpoint"],
              "connections": ["smpp_user", "smsc", "client_smsc", "vendor_bind", "http_user", "http_endpoint"]}


def _list_binds(request, ctx, slug):
    types = BIND_TYPES[slug]
    wanted = request.GET.get("type")
    if wanted:
        if wanted not in types:
            raise ApiError(400, "invalid", f"type must be one of {', '.join(types)}.")
        types = [wanted]
    account_id = _int(request, "account_id")
    rows = []
    for t in types:
        qs = at.bind_queryset(ctx, t)
        if qs is None:
            continue
        if account_id:
            qs = qs.filter(account_id=account_id)
        rows += [at._bind_row(t, b) for b in qs.select_related("account").order_by("pk")]
    limit = _int(request, "limit", 100, 1, MAX_LIMIT)
    offset = _int(request, "offset", 0, 0)
    return {"data": rows[offset:offset + limit], "total": len(rows), "limit": limit, "offset": offset}


def _list_groups(request, ctx):
    from inventory.models import BillingGroup
    qs = (BillingGroup.objects.select_related("supplier", "country", "currency")
          .prefetch_related("rates__payment_terms").annotate(n=Count("numbers")))
    q = request.GET.get("q", "").strip()
    if q:
        qs = qs.filter(Q(title__icontains=q) | Q(country__name__icontains=q) | Q(network__icontains=q))
    if request.GET.get("supplier_id"):
        qs = qs.filter(supplier_id=_int(request, "supplier_id"))
    money = ctx.can("money")

    def row(g):
        out = {"id": g.pk, "name": g.title, "supplier": g.supplier.title, "supplier_id": g.supplier_id,
               "country": g.country.name, "network": g.network or None, "used_for": g.get_routing_type_display(),
               "currency": g.currency.code if g.currency_id else None, "numbers": g.n, "active": g.active,
               "blocked": g.blocked}
        if money:
            out["rates"] = [{"channel": r.get_channel_display(),
                             "payment_terms": r.payment_terms.title if r.payment_terms_id else None,
                             "rate_in": str(r.rate_in), "rate_out": str(r.rate_out)} for r in g.rates.all()]
        return out
    return _page(request, qs.order_by("title"), row)


def _list_numbers(request, ctx):
    from inventory.models import Allocation, Number
    now = timezone.now()
    live = Q(ends_at__isnull=True) | Q(ends_at__gt=now)
    qs = Number.objects.select_related("billing_group")
    if request.GET.get("billing_group_id"):
        qs = qs.filter(billing_group_id=_int(request, "billing_group_id"))
    starts = at._digits(request.GET.get("starts_with", ""))
    if starts:
        qs = qs.filter(number__startswith=starts)
    if request.GET.get("client_id"):
        qs = qs.filter(pk__in=Allocation.objects.filter(live, client_id=_int(request, "client_id"))
                       .values("number_id"))
    if _flag(request, None, "unallocated"):
        qs = qs.exclude(pk__in=Allocation.objects.filter(live).values("number_id"))

    def row(n):
        given = [{"client": a.client.title, "client_id": a.client_id, "channel": a.get_channel_display()}
                 for a in n.allocations.filter(live).select_related("client")]
        return {"number": n.number, "billing_group": n.billing_group.title, "billing_group_id": n.billing_group_id,
                "blocked": n.blocked, "given_to": given}
    return _page(request, qs.order_by("number"), row)


def _list_rates(request, ctx):
    from wholesale.models import BuyRate, SellRate
    which = request.GET.get("kind", "sell").lower()
    if which not in ("sell", "buy"):
        raise ApiError(400, "invalid", "kind must be sell (what suppliers pay us) or buy (what we pay clients).")
    qs = (SellRate if which == "sell" else BuyRate).objects.select_related("account", "account__currency",
                                                                            "country", "network")
    if request.GET.get("account_id"):
        qs = qs.filter(account_id=_int(request, "account_id"))
    country = request.GET.get("country", "").strip()
    if country:
        c = K.find_country(country)
        if not c:
            raise ApiError(400, "invalid", f"Country “{country}” isn't one we know.")
        qs = qs.filter(country=c)

    def row(r):
        return {"id": r.pk, "kind": which, "account": r.account.title, "account_id": r.account_id,
                "country": r.country.name, "network": f"{r.network.mcc}-{r.network.mnc}" if r.network_id else None,
                "network_name": r.network.name if r.network_id else None, "rate": str(r.rate),
                "currency": r.account.currency.code if r.account.currency_id else None,
                "updated_at": r.updated_at}
    return _page(request, qs.order_by("account__title", "country__name", "pk"), row)


def _plan_row(p):
    return {"id": p.pk, "name": p.title, "mode": p.get_mode_display(),
            "min_delivery_pct": p.min_delivery_pct, "notes": p.notes or None,
            "used_by": [{"account": c.account.title, "account_id": c.account_id}
                        for c in p.customer_set.select_related("account")],
            "entries": [{"id": e.pk, "country": e.country.name if e.country_id else None,
                         "network": f"{e.network.mcc}-{e.network.mnc}" if e.network_id else None,
                         "client": e.vendor.title, "client_id": e.vendor_id, "priority": e.priority,
                         "share": e.share} for e in p.entries.all()]}


def _list_plans(request, ctx):
    from wholesale.models import RoutePlan
    qs = RoutePlan.objects.prefetch_related("entries__vendor", "entries__country", "entries__network")
    return _page(request, qs.order_by("title"), _plan_row)


LISTS = {"accounts": _list_accounts, "billing-groups": _list_groups, "numbers": _list_numbers,
         "rates": _list_rates, "route-plans": _list_plans}


# --- Creating and updating (the import engine) ------------------------------------------------

def _short(report):
    counts = {k["key"]: {"new": k["new"], "updated": k["updated"], "unchanged": k["kept"], "problems": k["problems"]}
              for k in report["kinds"]}
    return {"saved": report.get("saved", False), "counts": counts, "notes": report["notes"],
            "connections_to_switch_over": report["connections"]}


def _problems(report):
    return [{"kind": p["kind"], "row": p["row"] - 2, "message": p["msg"]} for p in report["problems"]]


def run_setup(ctx, rows_by_kind, number_ranges=None, update=False, check_only=False, title=""):
    """Check, then save all or nothing. Returns (status code, answer)."""
    if not is_owner(ctx.user):
        raise ApiError(403, "owner_only", "Creating and updating in bulk needs a key that works as the portal owner "
                                          "(the same rule as Import data). For one change use /api/v1/changes/.")
    rows = dict(rows_by_kind or {})
    if number_ranges:
        rows["numbers"] = list(rows.get("numbers") or []) + ct._expand_ranges(number_ranges)
    for key, kind_rows in rows.items():
        if isinstance(kind_rows, list) and any(not isinstance(r, dict) for r in kind_rows):
            raise ApiError(400, "invalid", f"{key}: every row must be a JSON object of column: value.")
    sheets = ct._sheets(rows)
    key = ctx.key
    batch = ImportBatch(created_by=ctx.user, filename=(title or f"Setup API: {key.name}")[:200], sheets=sheets,
                        existing=ImportBatch.UPDATE if update else ImportBatch.SKIP,
                        connections=ImportBatch.AS_FILE, ai_note=f"Setup API key {key.shown}…"[:300])
    report = engine.run(batch, ctx.user, commit=not check_only, strict=True)
    answer = {"checked_only": check_only, **_short(report)}
    if report["problem_total"]:
        answer["problems"] = _problems(report)
        answer["problem_total"] = report["problem_total"]
        if check_only:
            return 200, answer
        return 422, {"error": {"code": "invalid_rows",
                               "message": f"{report['problem_total']} row(s) have problems, so nothing was saved. "
                                          "Fix them and send the whole request again."}, **answer}
    if check_only:
        return 200, answer
    batch.sheets = [{**s, "rows": [], "row_numbers": []} for s in sheets]  # rows can hold passwords: never kept
    batch.report, batch.status, batch.imported_at = report, ImportBatch.IMPORTED, timezone.now()
    batch.save()
    log(ctx.user, "import.run", batch.filename, via=VIA, rows=report["good"], key=key.name, import_id=batch.pk)
    answer["record"] = f"/import/{batch.pk}/"
    made = any(c["new"] for c in answer["counts"].values())
    return (201 if made else 200), answer


def _rows_from(body, kind):
    """A resource POST/PUT body: one row object, a list of rows, or {"rows": [...], "number_ranges": [...]}."""
    if isinstance(body, list):
        return {kind: body}, None
    if isinstance(body, dict) and ("rows" in body or "number_ranges" in body):
        extra = set(body) - {"rows", "number_ranges", "check_only", "title"}
        if extra:
            raise ApiError(400, "invalid", f"Unknown fields: {', '.join(sorted(extra))}. Put each row's columns "
                                           "inside rows.")
        if body.get("number_ranges") and kind != "numbers":
            raise ApiError(400, "invalid", "number_ranges only works on /api/v1/numbers/ and /api/v1/setup/.")
        return {kind: body.get("rows") or []} if body.get("rows") is not None else {}, body.get("number_ranges")
    if isinstance(body, dict):
        return {kind: [body]}, None
    raise ApiError(400, "invalid", "Send one row as a JSON object, a list of rows, or {\"rows\": [...]}.")


# --- Single changes (ChangeRequest kinds) -----------------------------------------------------

def make_change(ctx, kind, params, reason="", source=""):
    """Prepare one change and apply it straight away if this login may. Returns (status code, answer)."""
    from monitor.notify import owner_emails
    k = ch.kind_for(kind)
    params = dict(params or {})
    if not ch.may_request(ctx, k, params, via=VIA):
        raise ApiError(403, "forbidden", "The login this key works as can't make that kind of change.")
    obj = k.target(ctx, params)
    after = k.new_values(obj, params)
    before = k.snapshot(obj)
    if not isinstance(k, ch.RetryMessages) and all(before.get(f) == ch._plain(v) for f, v in after.items()):
        return 200, {"status": "unchanged", "summary": "That's already the current setting; nothing changed."}
    if isinstance(k, ch.RetryMessages):
        params["message_ids"] = obj
    summary = k.describe(obj, before, after)[:300]
    stored = {**params, "after": {f: ch._plain(v) for f, v in after.items()}, "via": VIA,
              "source": (source or f"Setup API key {ctx.key.name}")[:200]}
    stored.pop("set", None)  # the raw input can hold a password; "after" has what's needed
    c = ChangeRequest.objects.create(requested_by=ctx.user, kind=k.name, params=stored, before=before,
                                     summary=summary, reason=(reason or "")[:2000])
    if not ch.may_approve(ctx.user, c):
        ch._email(c, owner_emails(c.tenant))
        return 202, {"id": c.pk, "status": "waiting_for_approval", "summary": summary,
                     "note": f"The login this key works as can't make this change itself, so it was sent to the "
                             f"portal owner to approve at /help/changes/{c.pk}/ (expires in 24 hours)."}
    ok, msg = ch.approve(c, ctx.user, via=VIA)
    c.refresh_from_db()
    if not ok:
        return 409, {"error": {"code": "not_applied", "message": msg}, "id": c.pk, "status": c.status}
    return 200, {"id": c.pk, "status": "applied", "summary": summary, "result": msg,
                 "undo": f"/help/changes/{c.pk}/" if ch.can_undo(c) else None}


def _change_row(c):
    return {"id": c.pk, "kind": c.kind, "status": c.status, "status_text": c.get_status_display(),
            "summary": c.summary, "result": c.result or None, "requested_at": c.created_at,
            "decided_at": c.decided_at}


# --- Views ------------------------------------------------------------------------------------

@endpoint()
def index(request, ctx):
    from core.access import sections
    key = ctx.key
    return _json({"api": f"Setup API {VERSION}", "portal": key.tenant.name, "key": key.name,
                  "works_as": key.user.get_full_name() or key.user.username,
                  "owner": is_owner(key.user), "can_change": key.can_change,
                  "areas": sorted(sections(key.user)),
                  "edit_rights": bool(is_owner(key.user) or key.user.profile.can_edit),
                  "docs": "/api/docs/", "openapi": "/api/v1/openapi.json"})


@endpoint()
def format_view(request, ctx):
    out = []
    for k in K.KINDS:
        out.append({"kind": k.key, "path": f"/api/v1/{SLUG_OF[k.key]}/", "what": k.label,
                    "columns": [{"key": c.key, "label": c.label, "required": c.required, "help": c.help,
                                 **({"choices": list(c.choices)} if c.choices else {}),
                                 **({"example": c.example} if c.example else {})} for c in k.cols]})
    return _json({"kinds": out})


@endpoint()
def resource(request, ctx, slug):
    if slug not in SLUGS:
        raise ApiError(404, "not_found", f"No such resource. Use one of: {', '.join(SLUGS)}.")
    if request.method == "GET":
        _need(ctx, *READ_SECTIONS[slug])
        if slug in BIND_TYPES:
            return _json(_list_binds(request, ctx, slug))
        return _json(LISTS[slug](request, ctx))
    if request.method not in ("POST", "PUT"):
        return error(405, "method_not_allowed", "Use GET to list, POST to create, PUT to create or update.")
    body = _body(request)
    rows, ranges = _rows_from(body, SLUGS[slug])
    status, answer = run_setup(ctx, rows, ranges, update=request.method == "PUT",
                               check_only=_flag(request, body, "check_only"),
                               title=body.get("title", "") if isinstance(body, dict) and "rows" in body else "")
    return _json(answer, status)


@endpoint()
def account_detail(request, ctx, pk):
    _need(ctx, "customers", "money")
    return _json(ct.get_account(ctx, pk))


@endpoint()
def plan_detail(request, ctx, pk):
    from wholesale.models import RoutePlan
    _need(ctx, "wholesale")
    p = RoutePlan.objects.prefetch_related("entries__vendor", "entries__country", "entries__network").filter(pk=pk)
    if not p:
        raise ApiError(404, "not_found", "No such route plan in this portal.")
    return _json(_plan_row(p[0]))


@endpoint()
def setup(request, ctx):
    if request.method != "POST":
        return error(405, "method_not_allowed", "POST a JSON body: {\"rows\": {kind: [rows]}}.")
    body = _body(request)
    if not isinstance(body, dict):
        raise ApiError(400, "invalid", "Send a JSON object: {\"rows\": {kind: [rows]}, ...}.")
    extra = set(body) - {"rows", "number_ranges", "update_existing", "check_only", "title"}
    if extra:
        raise ApiError(400, "invalid", f"Unknown fields: {', '.join(sorted(extra))}.")
    rows = body.get("rows") or {}
    if not isinstance(rows, dict):
        raise ApiError(400, "invalid", "rows must be an object: {kind: [rows]}. Kinds: " + ", ".join(K.BY_KEY) + ".")
    status, answer = run_setup(ctx, rows, body.get("number_ranges"), update=bool(body.get("update_existing")),
                               check_only=_flag(request, body, "check_only"), title=str(body.get("title") or ""))
    return _json(answer, status)


@endpoint()
def changes(request, ctx):
    if request.method == "GET":
        qs = ChangeRequest.objects.filter(requested_by=ctx.user, params__via=VIA).order_by("-pk")
        return _json(_page(request, qs, _change_row))
    if request.method != "POST":
        return error(405, "method_not_allowed", "GET lists this key's changes; POST makes one.")
    body = _body(request)
    if not isinstance(body, dict) or not body.get("kind"):
        raise ApiError(400, "invalid", "Send {\"kind\": ..., \"params\": {...}}. Kinds: " + ", ".join(ch.KINDS) + ".")
    extra = set(body) - {"kind", "params", "reason", "source"}
    if extra:
        raise ApiError(400, "invalid", f"Unknown fields: {', '.join(sorted(extra))}.")
    if not isinstance(body.get("params") or {}, dict):
        raise ApiError(400, "invalid", "params must be an object.")
    status, answer = make_change(ctx, body["kind"], body.get("params"), str(body.get("reason") or ""),
                                 str(body.get("source") or ""))
    return _json(answer, status)


@endpoint()
def change_detail(request, ctx, pk):
    c = ChangeRequest.objects.filter(pk=pk, requested_by=ctx.user).first()
    if not c:
        raise ApiError(404, "not_found", "No such change from this key's login.")
    c.expire_if_due()
    return _json(_change_row(c))


@endpoint()
def connection_detail(request, ctx, bind_type, pk):
    """GET one connection; PATCH its fields (passwords too), each saved as a logged, undoable change."""
    qs = at.bind_queryset(ctx, bind_type)
    if qs is None:
        if bind_type not in at._bind_models():
            raise ApiError(404, "not_found", "Connection types: " + ", ".join(at._bind_models()) + ".")
        raise ApiError(403, "forbidden", "The login this key works as can't see that kind of connection.")
    b = qs.select_related("account").filter(pk=pk).first()
    if not b:
        raise ApiError(404, "not_found", "No such connection in this portal.")
    if request.method == "GET":
        return _json(at._bind_row(bind_type, b))
    if request.method != "PATCH":
        return error(405, "method_not_allowed", "GET reads a connection; PATCH changes its fields.")
    body = _body(request)
    if not isinstance(body, dict) or not body:
        raise ApiError(400, "invalid", "Send the fields to change as a JSON object, e.g. {\"password\": \"...\"}.")
    fields = dict(body)
    reason = str(fields.pop("reason", "") or "")
    enabled = fields.pop("enabled", None)
    results = []
    if fields:
        status, answer = make_change(ctx, "edit_connection", {"bind_type": bind_type, "id": pk, "set": fields},
                                     reason)
        if status >= 400:
            return _json(answer, status)
        results.append(answer)
    if enabled is not None:
        status, answer = make_change(ctx, "set_bind_enabled", {"bind_type": bind_type, "id": pk,
                                                               "enabled": enabled}, reason)
        if status >= 400:
            return _json({**answer, "done_before_this": results}, status)
        results.append(answer)
    b.refresh_from_db()
    waiting = any(r["status"] == "waiting_for_approval" for r in results)
    return _json({"changes": results, "connection": at._bind_row(bind_type, b)}, 202 if waiting else 200)
