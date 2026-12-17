"""Changes the assistant may PROPOSE. None of them happen until a person approves.

Only the kinds listed in KINDS exist. Rates and prices, credit limits, passwords and deleting
anything are deliberately not on the list: those stay manual.

Flow: the model calls the `propose_change` tool -> a ChangeRequest is saved with the settings as
they are now (`before`) and a plain-words summary -> the portal's owners are emailed -> someone
with edit rights on that section approves or declines on /help/changes/<id>/ -> on approval we
check nothing changed in the meantime, apply it, log it as "via AI, approved by <name>", and
offer an undo while the setting still has the value we set.
"""
from decimal import Decimal, InvalidOperation

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from core.access import can, is_team

from .tools import ToolError, bind_queryset


def _plain(v):
    if isinstance(v, Decimal):
        return str(v)
    return v


class FieldChange:
    """Change one or two fields on one record, with undo."""
    undoable = True
    client_ok = False
    connector_only = False  # only offered through the Claude connector, where the person confirms it

    def __init__(self, name, section, title, model_for, fields, describe, clean=None, client_ok=False,
                 bind_types=None):
        self.name, self.section, self.title = name, section, title
        self.model_for, self.fields, self.describe_fn = model_for, fields, describe
        self.clean = clean or (lambda obj, p: p)
        self.client_ok = client_ok
        self.bind_types = bind_types

    def section_for(self, params):
        if self.bind_types and params.get("bind_type") == "vendor_bind":
            return "wholesale"
        return self.section

    def target(self, ctx, params):
        """The record, looked up as `ctx` may see it (ctx=None: any record in the portal)."""
        qs = self.model_for(ctx, params)
        if qs is None:
            raise ToolError("That isn't something this login can change.")
        obj = qs.filter(pk=params.get("id")).first()
        if not obj:
            raise ToolError("Couldn't find that record.")
        return obj

    def snapshot(self, obj):
        return {f: _plain(getattr(obj, f)) for f in self.fields}

    def new_values(self, obj, params):
        return self.clean(obj, params)

    def describe(self, obj, before, after):
        return self.describe_fn(obj, before, after)

    def apply(self, obj, after):
        for f, v in after.items():
            setattr(obj, f, v)
        try:
            obj.full_clean(exclude=[f.name for f in obj._meta.fields if f.attname not in after
                                    and f.name not in after], validate_unique=False)
        except ValidationError as e:
            raise ToolError("; ".join(f"{k}: {' '.join(v)}" for k, v in e.message_dict.items()))
        obj.save(update_fields=list(after))
        return "Done."

    def undo(self, obj, before):
        for f, v in before.items():
            setattr(obj, f, v)
        obj.save(update_fields=list(before))


def _binds(ctx, params):
    t = params.get("bind_type")
    if ctx is None:
        from .tools import _bind_models
        spec = _bind_models().get(t)
        return spec[0].objects.all() if spec else None
    return bind_queryset(ctx, t)


def _bind_name(obj):
    return f"{obj.title} ({obj.account})"


def _enabled_clean(obj, p):
    if not isinstance(p.get("enabled"), bool):
        raise ToolError("enabled must be true or false.")
    return {"enabled": p["enabled"]}


def _ips_clean(obj, p):
    if not hasattr(obj, "ip") or type(obj).__name__ not in ("SmppUser", "HttpUser"):
        raise ToolError("Allowed IPs can only be set on an SMPP login or an HTTP user.")
    from core.iplock import validate_ip_list
    ips = ", ".join(x.strip() for x in str(p.get("allowed_ips") or "").split(",") if x.strip())
    try:
        validate_ip_list(ips)
    except ValidationError as e:
        raise ToolError(" ".join(e.messages))
    return {"ip": ips}


def _rules(ctx, params):
    from sms.models import BlockRule
    return BlockRule.objects.all()


def _paused_clean(obj, p):
    if not isinstance(p.get("paused"), bool):
        raise ToolError("paused must be true or false.")
    return {"paused": p["paused"]}


def _rule_value_clean(obj, p):
    v = str(p.get("value") or "").strip()
    if not v or len(v) > 80:
        raise ToolError("The new value must be 1 to 80 characters.")
    if obj.rule_type == obj.LIMIT and not v.isdigit():
        raise ToolError("A limit rule's value is a whole number of SMS per hour.")
    return {"value": v}


def _entries(ctx, params):
    from wholesale.models import RouteEntry
    return RouteEntry.objects.select_related("plan", "vendor", "country")


def _share_clean(obj, p):
    s = p.get("share_pct")
    if s is not None and (not isinstance(s, int) or not 0 < s <= 100):
        raise ToolError("share_pct is a whole number from 1 to 100, or null for failover only.")
    return {"share": s}


def _vendor_clean(obj, p):
    from crm.models import Account
    v = Account.objects.filter(pk=p.get("vendor_id"), wholesale_vendor__isnull=False).first()
    if not v:
        raise ToolError("vendor_id must be an account set up as a Client we send SMS to (a wholesale vendor).")
    return {"vendor_id": v.pk}


def _account_name(pk):
    from crm.models import Account
    a = Account.objects.filter(pk=pk).first()
    return a.title if a else f"#{pk}"


def _nth(n):
    return {1: "first", 2: "second", 3: "third"}.get(n, f"number {n}")


def _priority_clean(obj, p):
    v = p.get("priority")
    if not isinstance(v, int) or not 1 <= v <= 99:
        raise ToolError("priority is a whole number from 1 (tried first) to 99.")
    return {"priority": v}


def routing_allowed(tenant):
    return bool(tenant and getattr(tenant, "ai_routing_changes", False))


ROUTING_OFF = ("AI routing changes are switched off for this portal. Give the advice and the money in/out instead; "
               "the person can change it on the Route plans page, or the portal owner can switch on \"AI may "
               "prepare routing changes\" in Help, Claude connector, Settings.")


class RouteChange(FieldChange):
    """A route plan change. Only when the portal allows AI routing changes; shows money per SMS before/after."""
    routing = True

    def money(self, obj, after):
        from .routemoney import lines
        return lines(obj, after)


def _customers(ctx, params):
    from wholesale.models import Customer
    qs = Customer.objects.select_related("account")
    if ctx is not None and ctx.is_client:
        return qs.filter(account=ctx.client)
    return qs


CAP_FIELDS = {"daily_message_cap": ("daily_limit", "daily message cap"),
              "monthly_message_cap": ("monthly_limit", "monthly message cap"),
              "daily_spend_cap": ("daily_spend_cap", "daily spend cap"),
              "monthly_spend_cap": ("monthly_spend_cap", "monthly spend cap")}


def _cap_clean(obj, p):
    which = CAP_FIELDS.get(p.get("cap"))
    if not which:
        raise ToolError(f"cap must be one of {', '.join(CAP_FIELDS)}.")
    field, _ = which
    v = p.get("value")
    if v is None:
        return {field: None}
    try:
        v = Decimal(str(v))
    except InvalidOperation:
        raise ToolError("value must be a number, or null for no cap.")
    if v <= 0:
        raise ToolError("value must be above 0, or null for no cap.")
    return {field: int(v) if field.endswith("_limit") else v}


def _show(v):
    return "none" if v in (None, "") else str(v)


def _cap_describe(o, b, a):
    field = next(iter(a))
    label = next(lbl for f, lbl in CAP_FIELDS.values() if f == field)
    return f"Change {o.account}'s {label} from {_show(b.get(field))} to {_show(a[field])}"


class CapChange(FieldChange):
    """Looked up by the customer's account id; which field changes depends on the cap asked for."""

    def target(self, ctx, params):
        qs = self.model_for(ctx, params)
        obj = qs.filter(account_id=params.get("id") or params.get("account_id")).first() if qs is not None else None
        if not obj:
            raise ToolError("That account isn't a wholesale customer this login can change.")
        return obj


def _suppliers(ctx, params):
    from crm.models import Account
    if ctx is not None and ctx.is_client:
        return None
    return Account.objects.filter(is_supplier=True)


SEND_BACK_FIELDS = ["send_back_smpp", "send_back_smpp_custom", "send_back_http", "send_back_sip"]


def _send_back_clean(obj, p):
    from crm.models import Account
    from .sendback import smpp_fields
    out = {}
    if p.get("smpp") not in (None, ""):
        out.update(smpp_fields(p["smpp"]))
    for key, field, choices in (("http", "send_back_http", Account.HTTP_SEND_BACK),
                                ("sip", "send_back_sip", Account.SIP_SEND_BACK)):
        if p.get(key) in (None, ""):
            continue
        try:
            v = int(p[key])
        except (TypeError, ValueError):
            v = None
        if v not in dict(choices):
            raise ToolError(f"{key} must be one of {', '.join(str(c) for c, _ in choices)}. Another code: ask "
                            "the platform team to add it to the list.")
        out[field] = v
    if not out:
        raise ToolError("Give at least one of smpp (e.g. 0x0B or ESME_RSUBMITFAIL), http or sip.")
    return out


def _send_back_text(values):
    from crm.models import Account
    from .sendback import smpp_label
    parts = []
    if "send_back_smpp" in values:
        key = values["send_back_smpp"]
        n = int(values.get("send_back_smpp_custom") or "0x0B", 16) if key == "custom" else int(key, 16)
        parts.append(f"SMPP {smpp_label(n)}" + (" written in hex" if key == "0x503" else ""))
    if "send_back_http" in values:
        parts.append(f"HTTP {dict(Account.HTTP_SEND_BACK).get(values['send_back_http'], values['send_back_http'])}")
    if "send_back_sip" in values:
        parts.append(f"calls SIP {dict(Account.SIP_SEND_BACK).get(values['send_back_sip'], values['send_back_sip'])}")
    return "; ".join(parts)


def _send_back_describe(o, b, a):
    return (f"Change what we send back to {o.title} for numbers that aren't ours: "
            f"{_send_back_text({f: b[f] for f in a})} → {_send_back_text(a)}")


class SendBackChange(FieldChange):
    """A Supplier's send-back codes. Only the fields given change; the rest are compared on approve."""

    def apply(self, obj, after):
        super().apply(obj, after)
        return "Saved. It's used from the next SMS or call they send us."


KINDS = {k.name: k for k in [
    FieldChange("set_bind_enabled", "customers", "Switch a connection on or off", _binds, ["enabled"],
                lambda o, b, a: f"{'Switch on' if a['enabled'] else 'Switch off'} {_bind_name(o)}",
                _enabled_clean, client_ok=True, bind_types=True),
    FieldChange("set_allowed_ips", "customers", "Change a login's allowed IP addresses", _binds, ["ip"],
                lambda o, b, a: f"Change allowed IPs on {_bind_name(o)} from \"{b['ip'] or 'any'}\" to "
                                f"\"{a['ip'] or 'any'}\"", _ips_clean, client_ok=True, bind_types=True),
    FieldChange("set_block_rule_paused", "sms", "Pause or resume a blocking rule", _rules, ["paused"],
                lambda o, b, a: f"{'Pause' if a['paused'] else 'Resume'} the blocking rule \"{o}\" "
                                f"({o.target_label()})", _paused_clean),
    FieldChange("edit_block_rule_value", "sms", "Change what a blocking rule checks for", _rules, ["value"],
                lambda o, b, a: f"Change the blocking rule \"{o}\" ({o.target_label()}) from \"{b['value']}\" "
                                f"to \"{a['value']}\"", _rule_value_clean),
    RouteChange("set_route_share", "wholesale", "Change a Client's share in a split route", _entries, ["share"],
                lambda o, b, a: f"In route plan {o.plan}, {o.country or 'all countries'}: change {o.vendor}'s share "
                                f"from {_show(b['share'])}% to {_show(a['share'])}%", _share_clean),
    RouteChange("set_route_vendor", "wholesale", "Send a route via another Client", _entries, ["vendor_id"],
                lambda o, b, a: f"In route plan {o.plan}, {o.country or 'all countries'}: send via "
                                f"{_account_name(a['vendor_id'])} instead of {o.vendor}", _vendor_clean),
    RouteChange("set_route_priority", "wholesale", "Change the order Clients are tried in", _entries, ["priority"],
                lambda o, b, a: f"In route plan {o.plan}, {o.country or 'all countries'}: try {o.vendor} "
                                f"{_nth(a['priority'])} instead of {_nth(b['priority'])}", _priority_clean),
    SendBackChange("set_send_back", "customers", "Change the code we send back to a Supplier", _suppliers,
                   SEND_BACK_FIELDS, _send_back_describe, _send_back_clean),
    CapChange("set_customer_cap", "wholesale", "Change a wholesale customer's message or spend cap", _customers,
              [f for f, _ in CAP_FIELDS.values()], _cap_describe, _cap_clean, client_ok=True),
]}


class RetryMessages:
    """Try passing failed inbound SMS on to the client again. No undo (a message can't be unsent)."""
    name, section, title, undoable, client_ok = "retry_failed_sms", "sms", "Retry failed SMS", False, True

    def section_for(self, params):
        return self.section

    def _qs(self, ctx):
        from sms.models import Message
        qs = Message.objects.filter(status=Message.FAILED)
        if ctx is not None and ctx.is_client:
            qs = qs.filter(client=ctx.client)
        return qs

    def target(self, ctx, params):
        ids = [str(i) for i in (params.get("message_ids") or [])][:50]
        if not ids:
            raise ToolError("message_ids: list the failed SMS ids to retry (max 50).")
        try:
            found = list(self._qs(ctx).filter(uuid__in=ids).values_list("uuid", flat=True))
        except ValidationError:
            raise ToolError("Those aren't valid SMS ids.")
        if not found:
            raise ToolError("None of those SMS are in 'Forward failed' state.")
        return [str(u) for u in found]

    def snapshot(self, ids):
        return {"message_ids": ids}

    def new_values(self, ids, params):
        return {"message_ids": ids}

    def describe(self, ids, before, after):
        return f"Try passing {len(ids)} failed SMS on to the client again"

    def apply(self, ids, after):
        from sms.models import Message
        from sms.routing import forward
        ok = sum(1 for m in self._qs(None).filter(uuid__in=ids).select_related("http_endpoint") if forward(m))
        return f"{ok} of {len(ids)} delivered to the client this time."


KINDS[RetryMessages.name] = RetryMessages()


# --- Editing a connection's details (Claude connector only) -------------------------------------

# bind_type: {field name the tool takes: model field}. Passwords are never shown back, only "changed".
EDITABLE = {
    "smpp_user": {"title": "title", "username": "username", "password": "password", "allowed_ips": "ip",
                  "system_type": "system_type"},
    "smsc": {"title": "title", "host": "ip", "port": "port", "username": "username", "password": "password",
             "system_type": "system_type", "transceiver": "transceiver"},
    "client_smsc": {"title": "title", "host": "host", "port": "port", "username": "username",
                    "password": "password", "system_type": "system_type", "transceiver": "transceiver",
                    "max_per_second": "tps"},
    "vendor_bind": {"title": "title", "host": "host", "port": "port", "username": "username",
                    "password": "password", "system_type": "system_type", "max_per_second": "tps"},
    "http_user": {"title": "title", "allowed_ips": "ip"},
    "http_endpoint": {"title": "title", "url": "url", "method": "method", "to_param": "to_param",
                      "from_param": "from_param", "message_param": "message_param"},
}
SECRET = {"password"}


def _shown(field, v):
    if field in SECRET:
        return "(hidden)" if v else "(none)"
    return _show(v)


class ConnectionEdit(FieldChange):
    """Fix a connection's details: a wrong System ID, password, host, port, IP lock, speed or name."""
    connector_only = True

    def __init__(self):
        super().__init__("edit_connection", "customers", "Fix a connection's details", _binds, [], None,
                         client_ok=False, bind_types=True)

    def _fields(self, obj):
        from .tools import _bind_models
        t = next(k for k, spec in _bind_models().items() if isinstance(obj, spec[0]))
        return EDITABLE[t]

    def snapshot(self, obj):
        return {f: _plain(getattr(obj, f)) for f in self._fields(obj).values()}

    def new_values(self, obj, params):
        allowed = self._fields(obj)
        wanted = params.get("set") or {}
        if not isinstance(wanted, dict) or not wanted:
            raise ToolError(f"set: give the fields to change, from: {', '.join(allowed)}.")
        out = {}
        for name, v in wanted.items():
            field = allowed.get(name)
            if not field:
                raise ToolError(f"“{name}” can't be changed on this kind of connection. Allowed: {', '.join(allowed)}.")
            if field == "ip":
                from core.iplock import validate_ip_list
                v = ", ".join(x.strip() for x in str(v or "").split(",") if x.strip())
                try:
                    validate_ip_list(v)
                except ValidationError as e:
                    raise ToolError(" ".join(e.messages))
            elif field in ("port", "tps"):
                try:
                    v = int(v)
                except (TypeError, ValueError):
                    raise ToolError(f"{name} must be a whole number.")
            elif field == "transceiver":
                if not isinstance(v, bool):
                    raise ToolError("transceiver must be true or false.")
            else:
                v = str(v if v is not None else "").strip()
            out[field] = v
        if out.get("username") and type(obj).__name__ == "SmppUser":
            from crm.models import SmppUser
            if SmppUser.unscoped.filter(username=out["username"]).exclude(pk=obj.pk).exists():
                raise ToolError(f"Login name “{out['username']}” is already used on this switch. Login names "
                                "are unique across the whole switch: pick another.")
        return out

    def describe(self, obj, before, after):
        names = {v: k for k, v in self._fields(obj).items()}
        parts = [f"{names[f].replace('_', ' ')} {_shown(f, before.get(f))} → {_shown(f, v)}"
                 for f, v in after.items()]
        name = obj.title or getattr(obj, "username", "") or getattr(obj, "url", "")
        return f"On {name} ({obj.account}): " + "; ".join(parts)

    def apply(self, obj, after):
        super().apply(obj, after)
        return "Saved; the switch picks it up within a minute."


KINDS["edit_connection"] = ConnectionEdit()


def kind_for(name):
    k = KINDS.get(name)
    if not k:
        raise ToolError(f"Unknown change. Allowed: {', '.join(KINDS)}.")
    return k


def _tenant_of(user):
    p = getattr(user, "profile", None)
    return getattr(p, "tenant", None)


def check_routing(user, kind):
    if getattr(kind, "routing", False) and not routing_allowed(_tenant_of(user)):
        raise ToolError(ROUTING_OFF)


def may_request(ctx, kind, params, via="assistant"):
    if getattr(kind, "connector_only", False) and via != "connector":
        return False
    if ctx.is_client:
        return kind.client_ok
    return is_team(ctx.user)


def may_approve(user, change):
    k = KINDS.get(change.kind)
    return bool(k) and is_team(user) and can(user, k.section_for(change.params), edit=True)


# --- The tool the model sees ------------------------------------------------------------------

def propose_tool(ctx):
    names = [n for n, k in KINDS.items() if (k.client_ok if ctx.is_client else True)
             and not getattr(k, "connector_only", False)
             and (routing_allowed(_tenant_of(ctx.user)) or not getattr(k, "routing", False))]
    if not names:
        return None
    return {
        "name": "propose_change",
        "description": (
            "Propose ONE fix for a person to approve. It changes nothing by itself: it files a request that the "
            "portal's owner (or a team member allowed to change that area) approves or declines. Only propose "
            "after you've looked up the facts, and only when it would fix the problem. Kinds and params "
            "(always include id = the record's id from a look-up):\n"
            "- set_bind_enabled: bind_type, id, enabled (true/false)\n"
            "- set_allowed_ips: bind_type (smpp_user or http_user), id, allowed_ips (comma separated; empty = any)\n"
            "- set_block_rule_paused: id (rule id), paused (true/false)\n"
            "- edit_block_rule_value: id (rule id), value\n"
            "- set_route_share: id (route entry_id), share_pct (1-100 or null)\n"
            "- set_route_vendor: id (route entry_id), vendor_id (the Client to send via)\n"
            "- set_route_priority: id (route entry_id), priority (1 = tried first)\n"
            "Routing kinds only exist when the portal owner switched on AI routing changes; each shows money in/out "
            "per SMS before and after.\n"
            "- set_customer_cap: id (the customer's account_id), cap (daily_message_cap, monthly_message_cap, "
            "daily_spend_cap or monthly_spend_cap), value (number or null for no cap)\n"
            "- retry_failed_sms: message_ids (list of inbound SMS ids in 'Forward failed')\n"
            "- set_send_back: id (the Supplier's account_id), and any of smpp (hex like 0x0B / 0x45 or an ESME_ "
            "name), http (404, 400 or 503), sip (404, 503, 480, 403, 502 or 604). Run send_back_check first.\n"
            "Not possible (tell the person to do it themselves or Send to support): rates and prices, credit "
            "limits, passwords, deleting anything, anything else."),
        "input_schema": {"type": "object", "additionalProperties": False, "required": ["kind", "params", "reason"],
                         "properties": {"kind": {"type": "string", "enum": names},
                                        "params": {"type": "object"},
                                        "reason": {"type": "string",
                                                   "description": "One or two sentences: the problem and why this "
                                                                  "fixes it, for the person approving."}}}}


def propose_change(ctx, kind=None, params=None, reason=""):
    from monitor.notify import owner_emails

    from .models import ChangeRequest
    k = kind_for(kind)
    params = dict(params or {})
    check_routing(ctx.user, k)
    if not may_request(ctx, k, params):
        raise ToolError("This login can't ask for that kind of change.")
    obj = k.target(ctx, params)
    after = k.new_values(obj, params)
    before = k.snapshot(obj)
    if not isinstance(k, RetryMessages) and all(before.get(f) == _plain(v) for f, v in after.items()):
        raise ToolError("That's already the current setting; nothing to change.")
    if isinstance(k, RetryMessages):
        params["message_ids"] = obj
    money = money_lines(ctx, k, obj, after)
    if money:
        params["money"] = money
    summary = k.describe(obj, before, after)[:300]
    c = ChangeRequest.objects.create(conversation=ctx.conversation, requested_by=ctx.user, kind=k.name,
                                     params={**params, "after": {f: _plain(v) for f, v in after.items()}},
                                     before=before, summary=summary, reason=(reason or "")[:2000])
    _email(c, owner_emails(c.tenant))
    return {"request_id": c.pk, "summary": summary, "status": "Waiting for approval", "money": money,
            "approve_at": f"/help/changes/{c.pk}/",
            "note": "Nothing has changed yet. Tell the person it's waiting for approval by the portal owner (or a "
                    "team member allowed to change it), expires in 24 hours, and give the link."}


def money_lines(ctx, kind, obj, after):
    """Money in/out per SMS before and after, for routing changes, if this login may see money."""
    if not hasattr(kind, "money") or not ctx.money:
        return []
    try:
        return kind.money(obj, after)
    except Exception:  # noqa: BLE001 - a pricing hiccup mustn't stop the proposal; the person can check Margins
        import logging
        logging.getLogger(__name__).exception("Couldn't price a routing change")
        return ["Couldn't work out the money for this change. Check the SMS margins page before confirming."]


def _email(change, to):
    from django.conf import settings

    from emails.sender import send
    link = f"{settings.SITE_URL.rstrip('/')}/help/changes/{change.pk}/" if getattr(settings, "SITE_URL", "") else \
        f"/help/changes/{change.pk}/"
    who = change.requested_by.get_full_name() or change.requested_by.email
    send("other", f"Approve a fix? {change.summary}"[:200], list(to),
         f"AI help proposed a change after a chat with {who}.\n\n"
         f"Change: {change.summary}\nWhy: {change.reason}\n\n"
         f"Nothing has changed yet. Approve or decline here (it expires in 24 hours):\n{link}\n",
         tenant=change.tenant)


# --- Approving --------------------------------------------------------------------------------

def _current(obj, change):
    return {f: _plain(getattr(obj, f)) for f in change.before}


def _coerce(obj, values):
    """JSON values back into what the model fields take."""
    out = {}
    for f, v in values.items():
        field = next((x for x in obj._meta.fields if x.attname == f or x.name == f), None)
        if v is not None and field is not None and field.get_internal_type() == "DecimalField":
            v = Decimal(str(v))
        out[f] = v
    return out


def approve(change, user, via="assistant"):
    """Apply an approved change. Returns (ok, message)."""
    from core.models import log

    from .models import ChangeRequest
    change.expire_if_due()
    if change.status != ChangeRequest.PENDING:
        return False, f"This request is {change.get_status_display().lower()}."
    if not may_approve(user, change):
        return False, "You don't have permission to change that."
    k = KINDS[change.kind]
    if getattr(k, "routing", False) and not routing_allowed(change.tenant):
        return False, "AI routing changes were switched off for this portal after this was prepared, so it wasn't applied."
    with transaction.atomic():
        locked = ChangeRequest.objects.select_for_update().get(pk=change.pk)
        if locked.status != ChangeRequest.PENDING:
            return False, f"This request is {locked.get_status_display().lower()}."
        try:
            if isinstance(k, RetryMessages):
                obj = k.target(None, change.params)
                result = k.apply(obj, change.params)
            else:
                p = {**change.params}
                obj = k.target(None, p)
                if _current(obj, change) != change.before:
                    _finish(change, ChangeRequest.STALE, user, "The setting changed after this was proposed.")
                    return False, "Something changed since this was proposed, so it wasn't applied. Ask AI help again."
                result = k.apply(obj, _coerce(obj, change.params["after"]))
        except ToolError as e:
            _finish(change, ChangeRequest.FAILED, user, str(e))
            return False, f"It couldn't be applied: {e}"
        _finish(change, ChangeRequest.APPLIED, user, result)
    log(user, f"{via}.{change.kind}", change.summary, via=via, change=change.pk,
        approved_by=user.email, requested_by=change.requested_by.email,
        **({"source": change.params["source"]} if change.params.get("source") else {}))
    return True, f"Done: {change.summary}. {result}"


def decline(change, user):
    from .models import ChangeRequest
    change.expire_if_due()
    if change.status != ChangeRequest.PENDING:
        return False, f"This request is {change.get_status_display().lower()}."
    if not may_approve(user, change):
        return False, "You don't have permission to decide this."
    _finish(change, ChangeRequest.DECLINED, user, "")
    return True, "Declined. Nothing was changed."


def can_undo(change):
    from .models import ChangeRequest
    k = KINDS.get(change.kind)
    return change.status == ChangeRequest.APPLIED and bool(k) and k.undoable


def undo(change, user):
    from core.models import log

    from .models import ChangeRequest
    if not can_undo(change):
        return False, "This change can't be undone."
    if not may_approve(user, change):
        return False, "You don't have permission to change that."
    k = KINDS[change.kind]
    try:
        obj = k.target(None, dict(change.params))
    except ToolError:
        return False, "The record is gone, so there's nothing to undo."
    after = change.params["after"]
    if {f: _plain(getattr(obj, f)) for f in after} != after:
        return False, "The setting has been changed again since, so undo was stopped. Change it by hand."
    k.undo(obj, _coerce(obj, {f: change.before[f] for f in after}))
    ChangeRequest.objects.filter(pk=change.pk).update(status=ChangeRequest.UNDONE,
                                                       result=f"Undone by {user.email}"[:300])
    log(user, f"assistant.{change.kind}.undo", change.summary, via="assistant", change=change.pk)
    return True, "Undone: the setting is back to how it was."


def _finish(change, status, user, result):
    from .models import ChangeRequest
    ChangeRequest.objects.filter(pk=change.pk).update(status=status, decided_by=user, decided_at=timezone.now(),
                                                       result=(result or "")[:300])
    change.status, change.decided_by, change.result = status, user, result
