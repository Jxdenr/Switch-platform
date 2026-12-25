"""connection_check: one call that says why a connection is down (or flapping) and what fixes it.

It reads what bind_history, list_binds and switch_status show separately (the connection itself, its last
week of connects, drops and refused logins, the codes behind them, the IP lock, the SMPP service) and turns the
pattern into a likely cause and next steps, so the assistant doesn't have to stitch three look-ups together.
"""
from datetime import timedelta

from django.conf import settings

from .tools import ToolError, _bind_row, _code, _plain, _t, bind_queryset

LIVE = ("smpp_user", "smsc", "client_smsc", "vendor_bind")
FLAPPING = 5  # drops in 24 hours
CREDENTIALS = {"smpp:0x0E", "smpp:0x0F"}  # invalid password, invalid system ID


def _cause(code, reason):
    """(kind, plain cause) for one refused or dropped event."""
    r = (reason or "").lower()
    if code in CREDENTIALS or "wrong password" in r or "password" in r and "refused" in r:
        return "credentials", "the login name or password doesn't match"
    if "allowed ip" in r or "whitelist" in r:
        return "ip", "the address it connected from isn't on the allowed IP list"
    if "disabled" in r or "switched off" in r:
        return "off", "the connection is switched off"
    if code == "net:timeout" or "no answer" in r or "timeout" in r:
        return "timeout", "no answer from their server: usually their firewall hasn't let our IP in, or it's down"
    if code == "net:refused" or "refused the connection" in r:
        return "port", "their server refused the connection: wrong host/port, or their SMPP service isn't running"
    if code == "smpp:0x0D":
        return "bindfail", "they refused the bind without saying why (often our IP not whitelisted or a bind limit)"
    if code.startswith("smpp:"):
        return "refused", "they refused our login"
    return "other", reason or "the connection closed"


def connection_check(ctx, bind_type, bind_id):
    from monitor.models import BindEvent
    qs = bind_queryset(ctx, bind_type)
    if qs is None:
        raise ToolError(f"No access to {bind_type} connections.")
    b = qs.select_related("account").filter(pk=bind_id).first()
    if not b:
        raise ToolError("No such connection in what this login can see. Use list_binds for the id.")
    row = _bind_row(bind_type, b)
    out = {"connection": row, "page": "/binds/"}
    findings, steps = [], []
    inbound = bind_type in ("smpp_user", "http_user")  # they connect to us

    if bind_type not in LIVE:
        out["status"] = "HTTP has no live link"
        findings.append(f"Last used: {row.get('last_used') or 'never'}." if bind_type == "http_user"
                        else "We call their URL per message; failures show on the SMS records.")
        steps.append("Look at the latest SMS on this connection (find_inbound_sms / find_outbound_sms) for the HTTP "
                     "code their side answered.")
        out.update(findings=findings, next_steps=steps)
        return _plain(out)

    since = ctx.now - timedelta(days=7)
    events = list(BindEvent.objects.filter(kind=bind_type, bind_id=b.pk, at__gte=since).order_by("-at", "-pk")[:500])
    day = ctx.now - timedelta(hours=24)
    count = {k: sum(1 for e in events if e.event == k) for k in (BindEvent.UP, BindEvent.DOWN, BindEvent.REFUSED)}
    drops_24h = sum(1 for e in events if e.event == BindEvent.DOWN and e.at >= day)
    last = {k: next((e for e in events if e.event == k), None) for k in count}
    out["last_7_days"] = {"connected": count[BindEvent.UP], "dropped": count[BindEvent.DOWN],
                          "login_refused": count[BindEvent.REFUSED], "dropped_last_24h": drops_24h,
                          "last_connected": _t(last[BindEvent.UP].at) if last[BindEvent.UP] else None,
                          "last_dropped": _t(last[BindEvent.DOWN].at) if last[BindEvent.DOWN] else None}
    latest_bad = next((e for e in events if e.event != BindEvent.UP), None)
    if latest_bad:
        out["latest_problem"] = {"at": _t(latest_bad.at), "event": latest_bad.get_event_display(),
                                 "reason": latest_bad.reason, "ip": latest_bad.ip or None,
                                 "code": _code(latest_bad.code)}
    up = bool(getattr(b, "bound", False))

    if not b.enabled:
        out["status"] = "Switched off"
        findings.append("It is switched off in the portal, so nothing connects on it.")
        steps.append("Switch it on (prepare_change set_bind_enabled) once the other side is ready.")
    elif up and drops_24h >= FLAPPING:
        out["status"] = "Up, but unstable"
        findings.append(f"Connected now, but it dropped {drops_24h} times in the last 24 hours.")
        steps.append("Compare drop times with the reasons in bind_history. Regular drops at the same interval usually "
                     "mean a keep-alive (enquire_link) timeout on one side; random drops point at the network.")
        steps.append("Take a capture (Capture button on the connection) during a drop and share the PCAP with them.")
    elif up:
        out["status"] = "Up"
        findings.append("Connected now" + (f", {drops_24h} drop(s) in the last 24 hours." if drops_24h else
                                           ", no drops in the last 24 hours."))
    else:
        out["status"] = "Down"
        if not events:
            if inbound:
                findings.append("No connection attempt in the last 7 days: their side hasn't tried to log in to us.")
                steps.append(f"Ask them to bind to {settings.SHOWN_SERVER_IP} port {settings.SHOWN_SMPP_PORT} "
                             f"with System ID {row.get('username')}, and check they have the current password.")
            else:
                findings.append("No connect or drop recorded in the last 7 days.")
                steps.append("Check switch_status: the service that makes our outbound binds may not be running.")
        else:
            kind, why = _cause(latest_bad.code if latest_bad else "", latest_bad.reason if latest_bad else "")
            findings.append(f"Latest problem: {why}.")
            if kind == "credentials":
                steps.append("Check the System ID and password on both sides match exactly (passwords are at most 8 "
                             "characters). If they lost it, set a new one and send it to them.")
            elif kind == "ip":
                ip = latest_bad.ip if latest_bad else ""
                findings.append(f"Allowed IPs on the login: {row.get('allowed_ips')}. They connected from {ip or '?'}.")
                steps.append(f"If {ip or 'that address'} is really theirs, add it to the login's allowed IPs "
                             "(prepare_change).")
            elif kind == "timeout":
                steps.append(f"Ask them to whitelist our IP {settings.SHOWN_SERVER_IP} for {row.get('host')}, and "
                             "confirm their SMSC is up.")
            elif kind == "port":
                steps.append(f"Confirm the host and port ({row.get('host')}) with them; their SMPP service may be down.")
            elif kind in ("bindfail", "refused"):
                steps.append("Send them the code below with the time: they can see why their server refused it. Ask "
                             f"them to check our IP {settings.SHOWN_SERVER_IP} is whitelisted and the bind limit.")
            if count[BindEvent.UP]:
                findings.append(f"It last connected at {out['last_7_days']['last_connected']}.")
            steps.append("A capture (Capture button on the connection) shows the exact exchange if it stays unclear.")
    if bind_type == "smpp_user" or not up:
        from core.monitor import service_rows
        smpp = next((r for r in service_rows() if r["name"] == ("smpp" if inbound else "router")), None)
        if smpp and smpp["value"] != "Running":
            findings.append(f"Our {smpp['label']} service is '{smpp['value']}' (last report {smpp['last']}): "
                            "that alone stops this connection.")
            steps.insert(0, "Our own service isn't running: that needs the platform admin, not the other side.")
    out.update(findings=findings, next_steps=steps,
               note="Built from the connection's own log (bind_history has the full list) and our services' status.")
    return _plain(out)


DESCRIPTION = (
    "Diagnose one connection in a single call: is it up, down, switched off or flapping, its last 7 days of "
    "connects, drops and refused logins, the latest problem with its real code and IP, the likely cause (wrong "
    "password, IP not allowed, their firewall, wrong port, our service down, never tried) and the next steps. "
    "Use it first for 'why is X's bind down?', 'is Core's connection stable?'. bind_type and bind_id come from "
    "list_binds. Read-only.")
