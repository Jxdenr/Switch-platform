"""The setup API's endpoints, in one list. The docs page and /api/v1/openapi.json are both built from
it (and from the import kinds' columns), so the docs can't drift from the code."""
from assistant import changes as ch
from imports import kinds as K

from .api import BIND_TYPES, MAX_LIMIT, RATE, READ_SECTIONS, SLUG_OF, SLUGS

PAGING = [("limit", f"How many to return (1 to {MAX_LIMIT}, default 100)."),
          ("offset", "How many to skip, for the next page (default 0).")]
LIST_FILTERS = {
    "accounts": [("q", "Part of the company name."), ("type", "supplier or client.")],
    "smpp-logins": [("account_id", "Only this company's logins.")],
    "connections": [("type", "One of " + ", ".join(BIND_TYPES["connections"]) + "."),
                    ("account_id", "Only this company's connections.")],
    "http-endpoints": [("account_id", "Only this company's web addresses.")],
    "billing-groups": [("q", "Part of the name, country or network."), ("supplier_id", "Only this supplier's.")],
    "numbers": [("billing_group_id", "Only this billing group."), ("starts_with", "Numbers starting with these digits."),
                ("client_id", "Only numbers given to this client."), ("unallocated", "true = only numbers not given "
                                                                                    "to anyone.")],
    "rates": [("kind", "sell (what a supplier pays us, default) or buy (what we pay a client)."),
              ("account_id", "Only this company's prices."), ("country", "Name, 2-letter code or dialling code.")],
    "route-plans": [],
}
WHAT = {
    "accounts": "Suppliers and clients (companies).",
    "smpp-logins": "SMPP logins other companies use to bind to us.",
    "connections": "Every connection both ways: SMPP logins to us, our binds to carriers, suppliers and clients' "
                   "SMPP servers, HTTP in and out. Create rows here for binds WE make (to a carrier or a client).",
    "http-endpoints": "Web addresses we POST a client's SMS to.",
    "billing-groups": "Number ranges from a supplier, with their country and rates in and out.",
    "numbers": "Phone numbers, their billing group, and the client each is given to (allocation).",
    "rates": "Outbound SMS prices per country or network: sell (a supplier pays us) and buy (we pay a client). "
             "Send hundreds of rows at once for a full rate deck.",
    "route-plans": "Route plans: which clients outbound SMS can go to, per country or network, and how one is "
                   "picked.",
}


def endpoints():
    """[(method, path, title, who, notes, query params, body)] for the docs page and OpenAPI."""
    out = [
        ("GET", "/api/v1/", "Who am I", "Any key", "The portal, the login the key works as, its areas and whether "
         "it can change things.", [], None),
        ("GET", "/api/v1/format/", "Columns for each kind", "Any key", "Every column each create/update takes, with "
         "help, allowed words and examples. Read this before your first write.", [], None),
    ]
    for slug, kind in SLUGS.items():
        k = K.BY_KEY[kind]
        areas = " or ".join(READ_SECTIONS[slug])
        out.append(("GET", f"/api/v1/{slug}/", f"List {k.sheet.lower()}", f"Login with {areas}", WHAT[slug],
                    LIST_FILTERS[slug] + PAGING, None))
        out.append(("POST", f"/api/v1/{slug}/", f"Create {k.sheet.lower()}", "Owner key that can change",
                    "One row (object), a list of rows, or {\"rows\": [...]}. Records that already exist are left as "
                    "they are (counted as unchanged). All or nothing: one bad row and nothing is saved."
                    + (" Also takes number_ranges: [{from, to, billing_group, supplier?, client?, client_rate?}]."
                       if kind == "numbers" else ""), [("check_only", "true = check only, save nothing.")], kind))
        out.append(("PUT", f"/api/v1/{slug}/", f"Create or update {k.sheet.lower()}", "Owner key that can change",
                    "Like POST, but records that already exist are updated with the values you send. Blank columns "
                    "keep their current value.", [("check_only", "true = check only, save nothing.")], kind))
    out += [
        ("GET", "/api/v1/accounts/{id}/", "One company", "Login with customers or money",
         "Contacts, every connection both ways, billing groups and price counts.", [], None),
        ("GET", "/api/v1/route-plans/{id}/", "One route plan", "Login with wholesale", "The plan and its entries.",
         [], None),
        ("GET", "/api/v1/connections/{type}/{id}/", "One connection", "Login with that area",
         "type: " + ", ".join(BIND_TYPES["connections"]) + ". Passwords are never shown.", [], None),
        ("PATCH", "/api/v1/connections/{type}/{id}/", "Change a connection", "Key that can change",
         "Send only the fields to change, e.g. {\"password\": \"N3wpass\"} or {\"allowed_ips\": \"203.0.113.10\"} "
         "or {\"enabled\": false}. Each is logged and can be undone from the portal. Fields by type: "
         + "; ".join(f"{t}: {', '.join(f)}" for t, f in ch.EDITABLE.items()) + "; every type: enabled.",
         [], "patch"),
        ("POST", "/api/v1/setup/", "Set up many kinds at once", "Owner key that can change",
         "{\"rows\": {kind: [rows]}, \"number_ranges\": [...], \"update_existing\": false, \"check_only\": false}. "
         "Kinds are saved in the right order (companies first, numbers after billing groups), so rows can point at "
         "companies and billing groups made in the same request. All or nothing.", [], "setup"),
        ("POST", "/api/v1/changes/", "Make one change", "Key that can change",
         "{\"kind\": ..., \"params\": {...}, \"reason\": \"...\"}. Applied straight away when the key's login "
         "may make it (200), otherwise sent to the portal owner to approve (202).", [], "change"),
        ("GET", "/api/v1/changes/", "Changes made with this key's login", "Any key", "Newest first.", PAGING, None),
        ("GET", "/api/v1/changes/{id}/", "One change", "Any key", "Its status: applied, waiting, declined, "
         "expired, undone.", [], None),
    ]
    return out


CHANGE_KINDS = {
    "set_bind_enabled": "bind_type, id, enabled (true/false)",
    "set_allowed_ips": "bind_type (smpp_user or http_user), id, allowed_ips (comma separated; empty = any)",
    "edit_connection": "bind_type, id, set = {field: value}. Same fields as PATCH /connections/.",
    "set_route_plan": "id (the outbound SMS supplier's account id), plan_id (route plan id, or null for none)",
    "set_route_share": "id (route entry id), share_pct (1-100, or null for failover only)",
    "set_route_vendor": "id (route entry id), vendor_id (the client's account id)",
    "set_customer_cap": "id (the supplier's account id), cap (daily_message_cap, monthly_message_cap, "
                        "daily_spend_cap or monthly_spend_cap), value (number, or null for no cap)",
    "set_block_rule_paused": "id (rule id), paused (true/false)",
    "edit_block_rule_value": "id (rule id), value",
    "retry_failed_sms": "message_ids (up to 50 inbound SMS ids that failed to forward)",
}
assert set(CHANGE_KINDS) == set(ch.KINDS), "document every change kind"

ERRORS = [
    ("400", "invalid / bad_json", "The request isn't right. The message says what to fix."),
    ("401", "unauthorized", "No key, a wrong key, or a revoked key."),
    ("403", "forbidden / read_only / owner_only", "The key or its login isn't allowed to do this, or the call came "
                                                  "from an IP address the key or login is locked away from."),
    ("404", "not_found", "No such record in this portal. Other portals' records are always 404."),
    ("409", "not_applied", "The change couldn't be applied (for example the setting changed in the meantime)."),
    ("422", "invalid_rows", "Some rows have problems. Nothing was saved; problems lists each one: kind, row "
                            "(counting from 0 in what you sent) and message."),
    ("429", "rate_limited", f"More than {RATE} requests a second with one key. Wait a second (Retry-After) and "
                            "try again."),
]


def openapi(base=""):
    """A plain OpenAPI 3.1 description, for tools that generate clients."""
    paths = {}
    for method, path, title, who, notes, params, body in endpoints():
        op = {"summary": title, "description": f"{notes}\n\nWho: {who}.",
              "parameters": [{"name": n, "in": "query", "required": False, "description": d,
                              "schema": {"type": "string"}} for n, d in params]
              + [{"name": p.strip("{}"), "in": "path", "required": True, "schema": {"type": "string"}}
                 for p in path.split("/") if p.startswith("{")],
              "responses": {"200": {"description": "OK"}, "201": {"description": "Created"},
                            **{code: {"description": f"{c}: {d}"} for code, c, d in ERRORS}}}
        if body in K.BY_KEY:
            k = K.BY_KEY[body]
            row = {"type": "object", "additionalProperties": False,
                   "required": [c.key for c in k.cols if c.required],
                   "properties": {c.key: {"type": "string", "description": c.help,
                                          **({"enum": list(c.choices)} if c.choices else {}),
                                          **({"examples": [c.example]} if c.example else {})} for c in k.cols}}
            op["requestBody"] = {"required": True, "content": {"application/json": {"schema": {"oneOf": [
                row, {"type": "array", "items": row},
                {"type": "object", "properties": {"rows": {"type": "array", "items": row},
                                                  "check_only": {"type": "boolean"}}}]}}}}
        elif body:
            op["requestBody"] = {"required": True, "content": {"application/json": {"schema": {"type": "object"}}}}
        paths.setdefault(path, {})[method.lower()] = op
    return {"openapi": "3.1.0",
            "info": {"title": "Switch setup API", "version": "1",
                     "description": "Create and update a portal's setup from your own systems. Docs: /api/docs/"},
            "servers": [{"url": base or "/"}],
            "components": {"securitySchemes": {"key": {"type": "http", "scheme": "bearer"}}},
            "security": [{"key": []}], "paths": paths}


__all__ = ["endpoints", "openapi", "CHANGE_KINDS", "ERRORS", "SLUG_OF"]
