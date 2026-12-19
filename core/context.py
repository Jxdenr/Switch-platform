from django.conf import settings


def ui(request):
    """Colourway and layout for the shell; stored per user, overridable by cookie."""
    cw, layout = "harbour", "sidebar"
    tenant = getattr(request, "tenant", None)
    if tenant and tenant.colourway:
        cw = tenant.colourway
    user = getattr(request, "user", None)
    if user and user.is_authenticated and hasattr(user, "profile"):
        cw, layout = user.profile.colourway or cw, user.profile.layout
    return {
        "ui_colourway": request.COOKIES.get("cw", cw),
        "ui_layout": request.COOKIES.get("layout", layout),
        "ui_debug": settings.DEBUG,
        "assistant_name": settings.ASSISTANT_NAME,
        "assistant_emoji": settings.ASSISTANT_EMOJI,
    }


def environment(request):
    """Which copy this is, for the TEST/LIVE marks on every page (see core/environment.py)."""
    from core.environment import is_production, label
    return {"app_env": settings.APP_ENV, "app_env_label": label(), "app_env_live": is_production()}


ICONS = {
    "home": '<path d="M2 7.5 8 2.5l6 5V14H2z"/>',
    "acc": '<circle cx="8" cy="5.5" r="2.8"/><path d="M2.5 14c.8-3 3-4.3 5.5-4.3s4.7 1.3 5.5 4.3"/>',
    "grp": '<rect x="2" y="2.5" width="12" height="4" rx="1"/><rect x="2" y="9.5" width="12" height="4" rx="1"/>',
    "num": '<path d="M5.5 2 4 14M12 2l-1.5 12M2 5.5h12M1.5 10.5h12"/>',
    "add": '<path d="M8 3v10M3 8h10"/>',
    "msg": '<path d="M2 3h12v8H6l-4 3z"/>',
    "live": '<circle cx="8" cy="8" r="2"/><path d="M4.5 4.5a5 5 0 0 0 0 7M11.5 4.5a5 5 0 0 1 0 7"/>',
    "stat": '<path d="M2.5 13.5V8M6.5 13.5V3M10.5 13.5V6.5M14 13.5V10"/>',
    "bind": '<path d="M6 10 10 6M4.5 7.5 3 9a2.5 2.5 0 0 0 3.5 3.5L8 11M8 5l1.5-1.5A2.5 2.5 0 0 1 13 7l-1.5 1.5"/>',
    "block": '<circle cx="8" cy="8" r="5.8"/><path d="m4 4 8 8"/>',
    "phone": '<path d="M4 2h2.5l1 3-1.5 1a7 7 0 0 0 3.5 3.5l1-1.5 3 1V12a2 2 0 0 1-2 2A10 10 0 0 1 2 4a2 2 0 0 1 2-2z"/>',
    "doc": '<path d="M4 1.5h5.5L12.5 4.5V14.5H4z"/><path d="M6 7.5h4.5M6 10h4.5"/>',
    "mail": '<rect x="2" y="3.5" width="12" height="9" rx="1"/><path d="m2.5 4.5 5.5 4 5.5-4"/>',
    "bell": '<path d="M4 11V7a4 4 0 0 1 8 0v4l1.5 1.5h-11zM6.5 14h3"/>',
    "chat": '<path d="M2 3h12v8H7l-3 3v-3H2z"/><path d="M5 6.5h6M5 8.5h4"/>',
    "set": '<circle cx="8" cy="8" r="2.2"/><path d="M8 1.5v2M8 12.5v2M1.5 8h2M12.5 8h2M3.4 3.4l1.4 1.4M11.2 11.2l1.4 1.4M3.4 12.6l1.4-1.4M11.2 4.8l1.4-1.4"/>',
}

# (key, label, url, icon, who). who: a section key (team members need it; owners see all),
# "team" (any team member), "client" (client portal only), "all" (team and clients),
# "owner" (portal owners), or a tuple "section+client" written as ("sms", "client").
NAV = [
    ("Overview", [("dashboard", "Dashboard", "/", "home", "all"),
                  ("statements", "Statements", "/statements/", "doc", "client")]),
    ("Financials", [("documents", "Invoices", "/billing/documents/", "doc", "money"),
               ("ws_profit", "SMS margins", "/wholesale/profit/", "stat", ("wholesale", "money")),
               ("voice_margins", "Voice margins", "/voice/margins/", "phone", ("voice", "money")),
               ("reconcile", "Check a bill", "/billing/checks/", "doc", "money")]),
    ("Customers", [("suppliers", "Suppliers", "/suppliers/", "acc", "customers|money"),
                   ("supplier_traffic", "Supplier traffic", "/suppliers/traffic/", "stat", "money"),
                   ("clients", "Clients", "/clients/", "acc", "customers|money"),
                   ("binds", "Bind status", "/binds/", "bind", "customers"),
                   ("route_tests", "Route tests", "/tests/", "live", "customers|wholesale")]),
    ("Numbers", [("groups", "Billing groups", "/billing-groups/", "grp", "numbers"),
                 ("numbers", "Numbers", "/numbers/", "num", ("numbers", "client")),
                 ("addnumbers", "Add numbers", "/numbers/add/", "add", "numbers"),
                 ("womble", "Number allocations", "/numbers/allocations/", "live", "numbers")]),
    ("SMS", [("records", "SMS records", "/sms/records/", "msg", ("sms", "client")),
             ("ticker", "Live ticker", "/sms/ticker/", "live", ("sms", "client")),
             ("stats", "SMS stats", "/sms/stats/", "stat", "money"),
             ("blocking", "Blocking rules", "/sms/blocking/", "block", "sms")]),
    ("Outbound SMS", [("ws_overview", "Overview", "/wholesale/", "home", "wholesale"),
                   ("ws_messages", "Messages", "/wholesale/messages/", "msg", "wholesale"),
                   ("ws_replies", "Replies", "/wholesale/replies/", "msg", "wholesale"),
                   ("ws_quality", "Client quality", "/wholesale/quality/", "stat", "wholesale"),
                   ("ws_routes", "Route plans", "/wholesale/routes/", "grp", "wholesale"),
                   ("ws_networks", "Networks", "/wholesale/networks/", "num", "wholesale")]),
    ("Sending", [("my_sent", "Sent SMS", "/my/sent/", "msg", "sender"),
                 ("my_replies", "Replies", "/my/replies/", "chat", "sender"),
                 ("my_setup", "Sending setup", "/my/setup/", "set", "sender")]),
    ("Voice", [("cdrs", "Call records", "/voice/cdrs/", "phone", ("voice", "client")),
               ("voicestats", "Voice stats", "/voice/stats/", "stat", "money"),
               ("ivrs", "Phone menus", "/voice/menus/", "grp", "voice"),
               ("voicemail", "Voicemail", "/voice/voicemail/", "msg", "voice")]),
    ("Help", [("assistant", settings.ASSISTANT_NAME, "/help/", "chat", "all"),
              ("assistant_inbox", "Support inbox", "/help/inbox/", "bell", "team"),
              ("codes", "Status codes", "/codes/", "doc", "all"),
              ("claude", "Claude connector", "/claude/", "chat", "all")]),
    ("Portal", [("team", "Logins", "/team/", "acc", "owner"),
                ("portal_settings", "Settings", "/settings/", "set", "owner"),
                ("alerts", "Alerts", "/settings/alerts/", "bell", "owner"),
                ("activity", "Activity log", "/settings/activity/", "doc", "owner"),
                ("import", "Import data", "/import/", "add", "owner")]),
]
PLATFORM_NAV = [("Platform", [("platform", "Overview", "/platform/", "home", "platform"),
                              ("platform_portals", "Portals", "/platform/portals/", "acc", "platform"),
                              ("platform_binds", "All binds", "/platform/binds/", "bind", "platform"),
                              ("platform_errors", "Errors", "/platform/errors/", "block", "platform"),
                              ("platform_alerts", "Alerts", "/platform/alerts/", "bell", "platform"),
                              ("platform_email", "Email", "/platform/email/", "mail", "platform"),
                              ("platform_lists", "Shared lists", "/platform/lists/", "doc", "platform")]),
                ("Help", [("platform_runbook", "Runbook", "/platform/runbook/", "doc", "platform")])]


def _visible(who, user, is_client, is_sender=False):
    from .access import can, is_owner
    if who == "platform":
        return user.is_superuser
    if user.is_superuser:
        return False
    if who == "all":
        return True
    if who == "client":
        return is_client
    if who == "sender":  # a client login whose account sends SMS out through this portal
        return is_sender
    if who == "owner":
        return is_owner(user)
    if who == "team":
        return can(user)
    if isinstance(who, str) and "|" in who:  # any one of these areas is enough
        return any(can(user, s) for s in who.split("|"))
    parts = who if isinstance(who, tuple) else (who,)
    if "client" in parts and is_client:
        return True
    return all(can(user, s) for s in parts if s != "client")


def nav(request):
    from django.utils.safestring import mark_safe
    from .access import can, client_account
    from .models import SECTION_KEYS
    user = getattr(request, "user", None)
    if not (user and user.is_authenticated):
        return {"nav_groups": [], "binds_down": 0, "is_client_user": False}
    is_client = bool(client_account(user))
    is_sender = is_client and hasattr(client_account(user), "wholesale_customer")
    groups = []
    tenant = getattr(request, "tenant", None)
    ai_on = bool(tenant and tenant.assistant_enabled)
    for title, items in (PLATFORM_NAV if user.is_superuser else NAV):
        if title == "Help" and not user.is_superuser and not ai_on:
            items = [i for i in items if i[0] == "codes"]  # the code list doesn't need AI help
        visible = [{"key": k, "label": lbl, "url": url,
                    "icon": mark_safe(f'<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" '
                                      f'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">{ICONS[ic]}</svg>')}
                   for k, lbl, url, ic, who in items if _visible(who, user, is_client, is_sender)
                   and (k != "addnumbers" or can(user, "numbers", edit=True))]
        if is_sender and not client_account(user).is_client:
            # Sends SMS out only: the inbound pages (numbers, SMS to their numbers, calls) would always be empty.
            visible = [i for i in visible if i["key"] not in ("numbers", "records", "ticker", "cdrs")]
        if visible:
            groups.append({"title": title, "items": visible})
    # The menu item whose address is exactly this page wins over the page's own "nav" hint, so the
    # highlight always matches where you are (e.g. Add numbers, not Numbers, on /numbers/add/).
    nav_exact = next((i["key"] for g in groups for i in g["items"] if i["url"] == request.path), "")
    binds_down = 0
    if can(user, "customers"):
        from crm.models import SmppUser, Smsc
        from wholesale.models import VendorBind
        binds_down = (SmppUser.objects.filter(enabled=True, bound=False).count()
                      + Smsc.objects.filter(enabled=True, bound=False).count()
                      + VendorBind.objects.filter(enabled=True, bound=False).count())
    elif user.is_superuser:
        from .monitor import binds_down_count
        binds_down = binds_down_count()
    brand = tenant.name if tenant else "Switch platform"
    return {"nav_groups": groups, "nav_exact": nav_exact, "binds_down": binds_down, "is_client_user": is_client, "is_sender": is_sender,
            "show_binds": can(user, "customers"),
            # Which areas this login can open, so pages only link to places it's allowed in.
            "see": {k: is_client and k in ("numbers", "sms", "voice", "money") or can(user, k) for k in SECTION_KEYS}, "can_money": is_client or can(user, "money"),
            "can_change": not is_client and can(user, edit=True),
            "portal": tenant, "brand": brand, "ai_help": ai_on and not user.is_superuser, "ai_configured": bool(settings.ANTHROPIC_API_KEY), "brand_initials": "".join(w[0] for w in brand.split()[:2]).upper(),
            "user_role": ("Platform admin" if user.is_superuser else
                          {"owner": "Owner", "member": "Team", "client": "Client"}.get(user.profile.role, ""))}
