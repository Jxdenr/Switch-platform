"""Health of the whole switch, for the platform admin's master pages.

* Background services call ``beat(name)`` as they work. A beat older than the service's limit
  shows as "Not responding" on the master admin page.
* Errors logged by the app (a page crashing, a bind failing, a delivery loop failing) are copied
  into ``SystemEvent`` by ``core.errorlog.DbErrorHandler`` (wired up in settings.LOGGING).
* ``server_checks()`` reads disk, memory and load of the machine, and whether the database and
  Jasmin answer.
* ``portal_rows()``, ``all_binds()`` and ``problems()`` look across every portal. They return
  health only (bind state, counts, error text), never message contents, numbers or money.

Everything here is platform-level code: it deliberately reads across portals with
``tenancy.all_tenants()``. Only platform-admin views may call it.
"""
import asyncio
import logging
import os
import shutil
import socket
import threading
import time
from datetime import timedelta

from django.conf import settings
from django.db import connection
from django.utils import timezone

from . import tenancy

OK, WARN, DOWN, UNKNOWN = "ok", "warn", "down", "unknown"

# name, label, what it does, how long without a beat before it counts as not responding.
SERVICES = [
    ("worker", "Forwarding worker", "Passes inbound SMS on to clients' web addresses and retries failed ones.",
     timedelta(minutes=5)),
    ("smpp", "SMPP server", "Port 2775. Where suppliers and clients bind to us.", timedelta(minutes=3)),
    ("router", "Outbound SMS router", "Binds out to vendors and sends customers' outbound SMS.", timedelta(minutes=3)),
    ("bindstatus", "Bind status check", "Every minute: sends SMSC changes to Jasmin and reads which carrier "
                                        "binds are up.", timedelta(minutes=5)),
    ("alerts", "Alert checker", "Every minute: emails portal owners and you when a bind drops or a service stops.",
     timedelta(minutes=5)),
    ("assistant", "AI help", "Answers the Ask for help chats in portals where AI help is switched on.",
     timedelta(minutes=5)),
    ("backups", "Nightly backups", "Saves the whole database every night, copies it off the server when that's set up, "
                                   "and once a week checks a backup really restores.", timedelta(hours=26)),
    ("statements", "Statements sender", "Checks every hour and emails monthly invoices and statements. Once a day it also clears "
     "SMS and call records older than each portal keeps them.",
     timedelta(hours=2, minutes=10)),
]
SERVICE_NAMES = [s[0] for s in SERVICES]

_last_written = {}
_BEAT_EVERY = 30  # seconds: busy loops call beat() constantly, write at most this often


def beat(name, note="", force=False):
    """Record that a background service is alive. Never raises: monitoring must not stop work."""
    now = time.monotonic()
    if not force and now - _last_written.get(name, -1e9) < _BEAT_EVERY:
        return
    _last_written[name] = now
    try:
        from .models import ServiceBeat
        t = timezone.now()
        b, created = ServiceBeat.objects.get_or_create(name=name, defaults={"last_beat": t, "started_at": t,
                                                                            "note": note[:200]})
        if not created:
            ServiceBeat.objects.filter(pk=b.pk).update(last_beat=t, note=note[:200])
    except Exception:  # noqa: BLE001  (database briefly away: the next beat will catch up)
        _last_written.pop(name, None)


def started(name):
    """Call once when a service process starts: resets its 'running since' time."""
    try:
        from .models import ServiceBeat
        t = timezone.now()
        ServiceBeat.objects.update_or_create(name=name, defaults={"last_beat": t, "started_at": t, "note": ""})
        _last_written[name] = time.monotonic()
    except Exception:  # noqa: BLE001
        pass


async def beat_forever(name, every=30):
    """For asyncio services (SMPP server, router): beat in the background while they run."""
    from .dbhealth import heal

    def safe(fn, *a):
        try:
            heal()
            fn(*a)
        except Exception:  # a database blip must not stop the heartbeat for good
            logging.getLogger(__name__).exception("Heartbeat for %s failed", name)
    await asyncio.to_thread(safe, started, name)
    while True:
        await asyncio.sleep(every)
        await asyncio.to_thread(safe, beat, name, "", True)


# --- Errors -----------------------------------------------------------------------------------

_guard = threading.local()
_recent = {}  # (source, message) -> monotonic time, to stop one fault flooding the table
_SAME_ERROR_GAP = 60


def record(source, message, detail="", level="error", tenant=None):
    """Save a problem for the platform admin's Errors page. Never raises."""
    if getattr(_guard, "busy", False):
        return
    key = (source, message[:200])
    now = time.monotonic()
    if now - _recent.get(key, -1e9) < _SAME_ERROR_GAP:
        return
    _recent[key] = now
    if len(_recent) > 500:
        _recent.clear()

    def write():
        _guard.busy = True
        try:
            from .models import SystemEvent
            SystemEvent.objects.create(source=source[:60], message=message[:500], detail=detail[-4000:],
                                       level=level, tenant_id=getattr(tenant, "pk", tenant))
        except Exception:  # noqa: BLE001
            pass
        finally:
            _guard.busy = False

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        write()
    else:  # inside an asyncio service: the ORM can't run on the event loop thread
        def write_and_close():
            try:
                write()
            finally:
                from django.db import connection
                connection.close()  # this short-lived thread's own connection: don't leave it open
        threading.Thread(target=write_and_close, daemon=True).start()


# --- Server and services ----------------------------------------------------------------------

def _fmt_bytes(n):
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit in ("B", "KB") else f"{n:.1f} {unit}"
        n /= 1024


def _meminfo():
    vals = {}
    with open("/proc/meminfo") as f:
        for line in f:
            k, v = line.split(":", 1)
            vals[k] = int(v.split()[0]) * 1024
    return vals["MemTotal"], vals.get("MemAvailable", vals.get("MemFree", 0))


def _tcp_ok(host, port, timeout=1.0):
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True
    except OSError:
        return False


def ago(dt, now=None):
    if not dt:
        return "never"
    s = int(((now or timezone.now()) - dt).total_seconds())
    if s < 90:
        return f"{max(s, 0)} sec ago"
    if s < 5400:
        return f"{s // 60} min ago"
    if s < 172800:
        return f"{s // 3600} hr ago"
    return f"{s // 86400} days ago"


def server_checks():
    """[{key, label, status, value, about}] for the machine and the things the app depends on."""
    out = [{"key": "web", "label": "Web portal", "status": OK, "value": "Answering",
            "about": "The website you're looking at. If this page loads, it's up."}]
    t0 = time.monotonic()
    try:
        with connection.cursor() as c:
            c.execute("SELECT 1")
        ms = (time.monotonic() - t0) * 1000
        out.append({"key": "database", "label": "Database", "status": OK if ms < 500 else WARN,
                    "value": f"Answering in {ms:.0f} ms",
                    "about": "Where every record is stored. Slow answers (over 500 ms) make the whole portal slow."})
    except Exception as e:  # noqa: BLE001
        out.append({"key": "database", "label": "Database", "status": DOWN, "value": str(e)[:80],
                    "about": "Where every record is stored. Nothing works without it."})
    host, port = settings.JASMIN_JCLI_HOST, settings.JASMIN_JCLI_PORT
    if host:
        up = _tcp_ok(host, port)
        out.append({"key": "jasmin", "label": "Jasmin (carrier binds)", "status": OK if up else DOWN,
                    "value": "Answering" if up else "Not answering",
                    "about": "The SMS gateway that holds our binds out to carriers' SMSCs. If it's down, "
                             "every SMSC bind is down."})
    try:
        du = shutil.disk_usage("/")
        pct = du.used / du.total * 100
        out.append({"key": "disk", "label": "Disk space", "status": OK if pct < 80 else WARN if pct < 90 else DOWN,
                    "value": f"{pct:.0f}% used ({_fmt_bytes(du.free)} free)",
                    "about": "Space for the database, backups and logs. Over 90% full, the database can stop "
                             "saving SMS."})
    except OSError:
        pass
    try:
        total, avail = _meminfo()
        pct = (total - avail) / total * 100
        out.append({"key": "memory", "label": "Memory", "status": OK if pct < 85 else WARN if pct < 95 else DOWN,
                    "value": f"{pct:.0f}% used ({_fmt_bytes(avail)} free)",
                    "about": "Working memory of the server. Near 100%, services get stopped by the system."})
    except (OSError, ValueError, KeyError):
        pass
    try:
        load, cpus = os.getloadavg()[0], os.cpu_count() or 1
        per = load / cpus
        out.append({"key": "load", "label": "Processor load", "status": OK if per < 0.8 else WARN if per < 1.5 else DOWN,
                    "value": f"{per * 100:.0f}% of {cpus} cores",
                    "about": "How busy the processors were over the last minute. Over 100% means work is queuing."})
    except OSError:
        pass
    try:
        with open("/proc/uptime") as f:
            up = float(f.read().split()[0])
        days, hours = int(up // 86400), int(up % 86400 // 3600)
        out.append({"key": "uptime", "label": "Server running for", "status": OK,
                    "value": f"{days} days {hours} hr" if days else f"{hours} hr {int(up % 3600 // 60)} min",
                    "about": "Time since the server last restarted. A sudden small number means it rebooted."})
    except (OSError, ValueError):
        pass
    return out


def service_rows(now=None):
    """[{name, label, about, status, last, since}] for each background service."""
    from .models import ServiceBeat
    now = now or timezone.now()
    beats = {b.name: b for b in ServiceBeat.objects.all()}
    rows = []
    for name, label, about, limit in SERVICES:
        b = beats.get(name)
        if not b:
            status, value = UNKNOWN, "Never reported"
        elif now - b.last_beat > limit:
            status, value = DOWN, "Not responding"
        else:
            status, value = OK, "Running"
        rows.append({"name": name, "label": label, "about": about, "status": status, "value": value,
                     "last": ago(b.last_beat, now) if b else "never",
                     "since": b.started_at if b else None, "note": b.note if b else ""})
    return rows


# --- Across portals ---------------------------------------------------------------------------

KIND_TO_US, KIND_SMSC, KIND_VENDOR, KIND_HTTP = "to_us", "smsc", "vendor", "http"
KINDS = [(KIND_TO_US, "They bind to us (SMPP)"), (KIND_SMSC, "We bind to a carrier (SMSC)"),
         (KIND_VENDOR, "We bind to a vendor (outbound)"), (KIND_HTTP, "We post to a client (HTTP)")]


def _state(enabled, bound):
    return "disabled" if not enabled else "up" if bound else "down"


def all_binds(tenant_id=None):
    """Every connection on the switch, every portal. Health only: no passwords, no traffic."""
    from crm.models import HttpEndpoint, SmppUser, Smsc
    from wholesale.models import VendorBind
    rows = []
    with tenancy.all_tenants():
        def scoped(qs):
            return qs.filter(tenant_id=tenant_id) if tenant_id else qs
        for u in scoped(SmppUser.objects.select_related("account")):
            rows.append({"tenant_id": u.tenant_id, "account": u.account, "kind": KIND_TO_US,
                         "role": "Client receives" if u.role == "client" else "Supplier sends",
                         "title": u.title, "where": f"user {u.username}" + (f", from {u.ip}" if u.ip else ""),
                         "state": _state(u.enabled, u.bound), "checked": u.last_status_at, "error": ""})
        for s in scoped(Smsc.objects.select_related("account")):
            rows.append({"tenant_id": s.tenant_id, "account": s.account, "kind": KIND_SMSC, "role": "Supplier sends",
                         "title": s.title, "where": f"{s.ip}:{s.port}, user {s.username}",
                         "state": _state(s.enabled, s.bound), "checked": s.last_status_at, "error": ""})
        for v in scoped(VendorBind.objects.select_related("account")):
            rows.append({"tenant_id": v.tenant_id, "account": v.account, "kind": KIND_VENDOR, "role": "We send",
                         "title": v.title, "where": f"{v.host}:{v.port}, user {v.username}",
                         "state": _state(v.enabled, v.bound), "checked": v.last_status_at, "error": v.last_error})
        for e in scoped(HttpEndpoint.objects.select_related("account")):
            rows.append({"tenant_id": e.tenant_id, "account": e.account, "kind": KIND_HTTP, "role": "Client receives",
                         "title": e.title, "where": e.url[:60], "state": "disabled" if not e.enabled else "web",
                         "checked": None, "error": ""})
    order = {"down": 0, "up": 1, "web": 2, "disabled": 3}
    rows.sort(key=lambda r: (order[r["state"]], r["tenant_id"], str(r["account"]), r["title"]))
    return rows


def binds_down_count():
    from crm.models import SmppUser, Smsc
    from wholesale.models import VendorBind
    with tenancy.all_tenants():
        return sum(M.objects.filter(enabled=True, bound=False).count() for M in (SmppUser, Smsc, VendorBind))


def portal_rows(now=None):
    """One row per portal: logins, binds up/down, failed deliveries and errors in 24 hours, last SMS."""
    from django.db.models import Count, Max, Q

    from crm.models import SmppUser, Smsc
    from sms.models import Message
    from wholesale.models import VendorBind

    from .models import Profile, SystemEvent, Tenant
    now = now or timezone.now()
    day = now - timedelta(hours=24)
    rows = {t.pk: {"t": t, "up": 0, "down": 0, "failed": 0, "errors": 0, "last_sms": None, "owners": 0,
                   "logins": 0} for t in Tenant.objects.order_by("name")}
    for r in Profile.objects.filter(tenant__isnull=False).values("tenant_id").annotate(
            n=Count("pk", filter=Q(user__is_active=True)), o=Count("pk", filter=Q(role=Profile.ROLE_OWNER))):
        rows[r["tenant_id"]].update(logins=r["n"], owners=r["o"])
    with tenancy.all_tenants():
        for M in (SmppUser, Smsc, VendorBind):
            for r in M.objects.filter(enabled=True).values("tenant_id").annotate(
                    up=Count("pk", filter=Q(bound=True)), down=Count("pk", filter=Q(bound=False))):
                rows[r["tenant_id"]]["up"] += r["up"]
                rows[r["tenant_id"]]["down"] += r["down"]
        for r in Message.objects.values("tenant_id").annotate(
                last=Max("received_at"), failed=Count("pk", filter=Q(status=Message.FAILED, received_at__gte=day))):
            rows[r["tenant_id"]].update(last_sms=r["last"], failed=r["failed"])
    for r in SystemEvent.objects.filter(at__gte=day, tenant__isnull=False, level="error").values("tenant_id").annotate(n=Count("pk")):
        if r["tenant_id"] in rows:
            rows[r["tenant_id"]]["errors"] = r["n"]
    out = list(rows.values())
    for r in out:
        r["status"] = (UNKNOWN if not r["t"].active else DOWN if r["down"] else
                       WARN if r["failed"] or r["errors"] or not r["owners"] else OK)
    return out


def failed_deliveries(hours=24):
    """Inbound SMS a client's system refused, grouped by portal and client, with the latest error."""
    from django.db.models import Count, Max

    from sms.models import Message
    since = timezone.now() - timedelta(hours=hours)
    with tenancy.all_tenants():
        groups = list(Message.objects.filter(status=Message.FAILED, received_at__gte=since)
                      .values("tenant_id", "client_id", "client__title")
                      .annotate(n=Count("pk"), last=Max("received_at")).order_by("-n")[:50])
        for g in groups:
            g["error"] = (Message.objects.filter(status=Message.FAILED, tenant_id=g["tenant_id"],
                                                 client_id=g["client_id"]).exclude(last_error="")
                          .order_by("-received_at").values_list("last_error", flat=True).first() or "")
    return groups


def failed_documents():
    """Invoices and statements that couldn't be emailed."""
    from crm.models import Document
    with tenancy.all_tenants():
        return list(Document.objects.filter(sent_at__isnull=True).exclude(last_error="")
                    .select_related("account").order_by("-created_at")[:30])


def problems(now=None):
    """What needs a person right now, most serious first: [{level, text, link, runbook}]."""
    from .models import SystemEvent
    now = now or timezone.now()
    out = []
    for c in server_checks():
        if c["status"] in (DOWN, WARN):
            out.append({"level": c["status"], "text": f"{c['label']}: {c['value']}", "link": "#server",
                        "runbook": "server-full" if c["key"] in ("disk", "memory", "load") else "restart"})
    for s in service_rows(now):
        if s["status"] == DOWN:
            out.append({"level": DOWN, "text": f"{s['label']} has not reported for {s['last'].replace(' ago', '')}.",
                        "link": "#services", "runbook": "restart"})
    for p in portal_rows(now):
        name = p["t"].name
        if p["down"]:
            out.append({"level": DOWN, "text": f"{name}: {p['down']} bind{'s' if p['down'] != 1 else ''} down.",
                        "link": f"/platform/binds/?portal={p['t'].pk}&state=down", "runbook": "bind-down"})
        if p["failed"]:
            out.append({"level": WARN, "text": f"{name}: {p['failed']} SMS a client's system refused in 24 hours.",
                        "link": "/platform/errors/#deliveries", "runbook": "deliveries"})
        if not p["owners"] and p["t"].active:
            out.append({"level": WARN, "text": f"{name}: no owner login, so nobody can manage it.",
                        "link": f"/platform/{p['t'].pk}/", "runbook": ""})
    n = SystemEvent.objects.filter(at__gte=now - timedelta(hours=1), level="error").count()
    if n:
        out.append({"level": WARN, "text": f"{n} error{'s' if n != 1 else ''} logged in the last hour.",
                    "link": "/platform/errors/", "runbook": "errors"})
    out += email_problems(now)
    out += backup_problems(now)
    out.sort(key=lambda p: {DOWN: 0, WARN: 1}.get(p["level"], 2))
    return out


def backup_problems(now):
    """No nightly backup yet, or backups that never leave this server."""
    if not getattr(settings, "BACKUPS_EXPECTED", True):
        return []
    from .models import ServiceBeat
    if not ServiceBeat.objects.filter(name="backups").exists():
        return [{"level": WARN, "text": "No nightly backup has been taken yet. If the server failed, data would be lost.",
                 "link": "#services", "runbook": "backup"}]
    if not getattr(settings, "BACKUP_REMOTE", ""):
        return [{"level": WARN, "text": "Backups are only kept on this server. If the server is lost, so are they.",
                 "link": "#services", "runbook": "backup"}]
    return []


def email_problems(now):
    """Email off, or emails failing: invoices, invites and alerts aren't reaching people."""
    from emails import sender
    from emails.models import EmailLog
    if not sender.configured():
        return [{"level": WARN, "text": "Email is off: invoices, invites and alerts aren't being emailed.",
                 "link": "/platform/email/", "runbook": "email"}]
    n = EmailLog.objects.filter(status=EmailLog.FAILED, at__gte=now - timedelta(hours=24)).count()
    if n:
        return [{"level": WARN, "text": f"{n} email{'s' if n != 1 else ''} failed to send in 24 hours.",
                 "link": "/platform/email/", "runbook": "email"}]
    return []
