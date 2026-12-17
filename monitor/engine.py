"""The alert checker. `manage.py check_alerts --loop` calls run() every minute.

Rules (explained to users on the Alerts page):
  * A connection is "down" when it is enabled but not bound.
  * We only alert about a connection that has been connected at least once since we started
    watching it, so a new login still waiting for the other side's first bind sends nothing.
  * A down alert goes out once it has been down for the portal's delay (default 3 minutes), so a
    quick reconnect sends nothing. A "back up" alert follows once it has been up for a minute.
  * Flapping guard: a connection that drops 3 times within an hour gets one "keeps dropping" alert,
    then no more until it has stayed in one state for 30 minutes ("steady again").
  * If the process that reports a kind of bind has stopped (its heartbeat is stale), we can't trust
    those binds' status, so we leave them alone and alert the platform admin about the process.
"""
from datetime import timedelta

from django.utils import timezone

from .models import AlertEvent, AlertSettings, Watch

UP_FOR = timedelta(seconds=50)        # "back up" once seen up on a later check
FLAP_WINDOW = timedelta(hours=1)
FLAP_DROPS = 3
STEADY_FOR = timedelta(minutes=30)


def _sources():
    from crm.models import ClientSmsc, SmppUser, Smsc
    from wholesale.models import VendorBind
    # bind kind -> (service that reports it, model, how to describe one)
    return {
        "smpp_user": ("smpp", SmppUser,
                      lambda o: f"{o.account} · {o.title} ({o.username}), their SMPP login to us"),
        "smsc": ("bindstatus", Smsc, lambda o: f"{o.account} · {o.title} ({o.ip}:{o.port}), our bind to their SMSC"),
        "vendor_bind": ("router", VendorBind,
                        lambda o: f"{o.account} · {o.title} ({o.host}:{o.port}), our bind to this vendor"),
        "client_smsc": ("smpp", ClientSmsc,
                        lambda o: f"{o.account} · {o.title} ({o.host}:{o.port}), our bind to this client's server"),
    }


def components(now=None):
    """[(name, label, up, last beat)] for every background service we expect to be running
    (the same services, names and limits as the master admin page, core.monitor.SERVICES)."""
    from core.models import ServiceBeat
    from core.monitor import SERVICES
    now = now or timezone.now()
    beats = {b.name: b.last_beat for b in ServiceBeat.objects.all()}
    src = {}
    for _, (proc, model, _) in _sources().items():
        src.setdefault(proc, []).append(model)
    out = []
    for name, label, _, limit in SERVICES:
        # unscoped: a platform-level yes/no across portals (the platform page has no portal open)
        expected = name in beats or any(m.unscoped.filter(enabled=True).exists() for m in src.get(name, []))
        if expected:
            at = beats.get(name)
            out.append((name, label, bool(at and now - at <= limit), at))
    return out


QUEUE_STUCK = timedelta(minutes=10)


def queues(now):
    """[(key, label, up, service)]: work a running service should have picked up and hasn't.
    A heartbeat only says the process is alive; it kept beating while it was stuck behind one failure or
    one Client's backlog. These look at the work itself. Items that were tried and are waiting to retry
    (a Client's URL is down) don't count: only items nobody has tried at all."""
    from django.conf import settings
    from sms.models import Message
    from sms.parts import deliverable
    from wholesale.models import OutboundMessage as M
    cut = now - QUEUE_STUCK
    # unscoped: platform-level yes/no across portals; only whether anything is stuck, no message details
    fwd = (Message.unscoped.filter(http_endpoint__isnull=False, status=Message.RECEIVED, forward_attempts=0,
                                   received_at__lt=cut).filter(deliverable(now)).exists())
    # The router refuses queued SMS after WHOLESALE_QUEUE_TIMEOUT, so anything older wasn't even looked at.
    late = cut - timedelta(seconds=settings.WHOLESALE_QUEUE_TIMEOUT)
    queued = M.unscoped.filter(status=M.QUEUED, test=False, created_at__lt=late).exists()
    import shutil
    try:
        du = shutil.disk_usage("/")
        disk_ok = du.used / du.total < 0.9
    except OSError:
        disk_ok = True
    return [("queue:disk", "Server disk over 90% full: the database will stop saving SMS when it's full",
             disk_ok, "alerts"),
            ("queue:forward", "Incoming SMS for Clients' URLs not sent on for 10 minutes", not fwd, "worker"),
            ("queue:wholesale", "Outgoing SMS left in the queue past its time limit", not queued, "router")]


def observe(now):
    """[(key, tenant id, label, up)] for everything we can see now, and the bind kinds we can't trust."""
    seen, blind = [], set()
    found = components(now)
    comps = {name: up for name, _, up, _ in found}
    for name, label, up, _ in found:
        if name != "alerts":  # the checker can't watch itself; /health/status/ does
            seen.append((f"component:{name}", None, f"{label} (background service)", up))
    for key, label, up, proc in queues(now):
        if comps.get(proc, False):  # if the service itself is down, that alert already says it
            seen.append((key, None, label, up))
        else:
            blind.add("queue")
    for kind, (proc, model, describe) in _sources().items():
        if not comps.get(proc, False):
            blind.add(kind)
            continue
        for o in model.objects.filter(enabled=True).select_related("account"):
            seen.append((f"{kind}:{o.pk}", o.tenant_id, describe(o)[:300], o.bound))
    return seen, blind


def _ago(delta):
    m = int(delta.total_seconds() // 60)
    return f"{m} min" if m < 120 else f"{m // 60} h {m % 60} min"


def step(w, now, delay):
    """Move one watch on. Returns the events to send (kind, detail)."""
    if w.flapping:
        if now - w.since >= STEADY_FOR:
            w.flapping, w.drops = False, []
            w.alerted = not w.up
            state = "connected" if w.up else "still down"
            return [(AlertEvent.STEADY, f"Stopped dropping: {state} for the last {_ago(now - w.since)}.")]
        return []
    if not w.up and w.ever_up and not w.alerted and now - w.since >= delay:
        w.alerted = True
        return [(AlertEvent.DOWN, f"Not connected since {_when(w.since)} ({_ago(now - w.since)}).")]
    if w.up and w.alerted and now - w.since >= UP_FOR:
        w.alerted = False
        return [(AlertEvent.UP, f"Connected again since {_when(w.since)}.")]
    return []


def _when(t):
    return timezone.localtime(t).strftime("%d %b %H:%M %Z")


def run(now=None, send=True):
    """One check. Returns the AlertEvents created."""
    from .notify import dispatch
    now = now or timezone.now()
    seen, blind = observe(now)
    watches = {w.key: w for w in Watch.objects.all()}
    delays = {s.tenant_id: timedelta(minutes=s.down_after) for s in AlertSettings.objects.all()}
    platform_delay = timedelta(minutes=AlertSettings.for_platform().down_after)
    events = []
    keys = set()
    for key, tenant_id, label, up in seen:
        keys.add(key)
        is_component = key.startswith(("component:", "queue:"))
        w = watches.get(key)
        if w is None:
            # First sight: remember it, alert nothing yet. Processes count as "worked before".
            Watch.objects.create(key=key, tenant_id=tenant_id, label=label, up=up, since=now,
                                 ever_up=up or is_component, checked_at=now)
            continue
        w.label, w.checked_at = label, now
        if w.up != up:
            w.up, w.since = up, now
            if up:
                w.ever_up = True
            elif w.ever_up:
                w.drops = [d for d in w.drops if now - _parse(d) <= FLAP_WINDOW] + [now.isoformat()]
                if len(w.drops) >= FLAP_DROPS and not w.flapping:
                    w.flapping = True
                    events.append((w, AlertEvent.FLAPPING,
                                   f"Dropped {len(w.drops)} times in the last hour. We'll stay quiet about it until "
                                   f"it has been steady for 30 minutes."))
        delay = platform_delay if is_component else delays.get(tenant_id, timedelta(minutes=3))
        events += [(w, kind, detail) for kind, detail in step(w, now, delay)]
        w.save()
    # Binds deleted or disabled since: forget them quietly. Binds we're blind to: keep as they are.
    gone = [k for k in watches if k not in keys and k.split(":")[0] not in blind]
    Watch.objects.filter(key__in=gone).delete()
    created = [AlertEvent.objects.create(tenant_id=w.tenant_id, kind=kind, label=w.label, detail=detail)
               for w, kind, detail in events]
    if send and created:
        dispatch(created)
    return created


def _parse(s):
    from datetime import datetime
    return datetime.fromisoformat(s)


TRAFFIC_REPEAT_HOURS = 24


def traffic(now=None, send=True):
    """Traffic drops and delivery error spikes (the dashboard's Needs attention items, money left out),
    alerted to portals that switched on "Also alert on traffic drops and delivery errors". Each problem is
    alerted once, then again only if it's still there a day later. Returns the AlertEvents made."""
    import hashlib
    from datetime import timedelta
    from django.utils import timezone
    from core import attention
    from core.tenancy import use_tenant
    from .models import AlertEvent, AlertSettings, Watch
    from .notify import dispatch
    now = now or timezone.now()
    created = []
    for cfg in AlertSettings.objects.filter(tenant__isnull=False, enabled=True, traffic_alerts=True).select_related("tenant"):
        with use_tenant(cfg.tenant):
            w = attention.windows(now)
            found = attention._drop_items(w, cfg) + attention._error_items(w)
        prefix = f"traffic:{cfg.tenant_id}:"
        seen = set()
        for item in found:
            key = prefix + hashlib.sha1(f"{item['kind']}|{item['href']}|{item['title'].split(':')[0]}".encode()).hexdigest()[:16]
            seen.add(key)
            watch = Watch.objects.filter(key=key).first()
            if watch and watch.checked_at and watch.checked_at > now - timedelta(hours=TRAFFIC_REPEAT_HOURS):
                continue
            Watch.objects.update_or_create(key=key, defaults=dict(
                tenant=cfg.tenant, label=item["title"][:300], up=False, since=watch.since if watch else now,
                alerted=True, checked_at=now))
            created.append(AlertEvent.objects.create(tenant=cfg.tenant, kind=AlertEvent.TRAFFIC,
                                                     label=item["title"][:300], detail=item["detail"][:300]))
        Watch.objects.filter(key__startswith=prefix).exclude(key__in=seen).delete()  # cleared: alert afresh next time
    if created and send:
        dispatch(created)
    return created
