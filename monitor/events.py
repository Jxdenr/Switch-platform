"""Write the connection history (BindEvent). Called from the SMPP server, the wholesale router and
the Jasmin status job, inside their own database helpers (plain sync code, across portals)."""
import logging
from datetime import timedelta

from django.utils import timezone

logger = logging.getLogger(__name__)

KEEP_DAYS = 90
# A client stuck retrying a bad password every few seconds would fill the log: one row per bind
# and reason per this many minutes is enough to tell the story.
REFUSED_EVERY = timedelta(minutes=10)


def _label(kind, obj):
    if kind == "smpp_user":
        return f"{obj.title} ({obj.username})"
    host = getattr(obj, "host", None) or getattr(obj, "ip", "")
    return f"{obj.title} ({host}:{obj.port})"


def record(kind, obj, event, reason="", ip="", at=None, code=""):
    """Add one history row. Never raises: history must not break a bind."""
    import time

    from django.db import OperationalError
    for attempt in range(5):
        try:
            return _record(kind, obj, event, reason, ip, at, code)
        except OperationalError:  # database briefly locked: try again
            time.sleep(0.05 * (attempt + 1))
        except Exception:
            break
    logger.exception("Could not record bind event for %s %s", kind, getattr(obj, "pk", None))
    return None


def _record(kind, obj, event, reason, ip, at, code=""):
    from .models import BindEvent
    at = at or timezone.now()
    if event == BindEvent.REFUSED and BindEvent.objects.filter(
            kind=kind, bind_id=obj.pk, event=event, reason=reason[:300], at__gte=at - REFUSED_EVERY).exists():
        return None
    return BindEvent.objects.create(tenant_id=obj.tenant_id, account_id=obj.account_id, kind=kind,
                                    bind_id=obj.pk, label=_label(kind, obj)[:200], event=event,
                                    reason=reason[:300], ip=(ip or "")[:60], at=at, code=(code or "")[:24])


def changed(kind, model, pk, bound, reason="", ip="", code="", **extra):
    """Set a bind's bound flag (plus `extra` fields) and record a row only if it actually changed.
    Returns the bind (as it was before) when it changed, else None."""
    now = timezone.now()
    obj = model.objects.select_related("account").filter(pk=pk).first()
    model.objects.filter(pk=pk).update(bound=bound, last_status_at=now, **extra)
    if obj is not None and obj.bound != bound:
        record(kind, obj, "up" if bound else "down", reason, ip, at=now, code=code)
        return obj
    return None


def prune(now=None):
    from .models import BindEvent
    now = now or timezone.now()
    return BindEvent.objects.filter(at__lt=now - timedelta(days=KEEP_DAYS)).delete()[0]
