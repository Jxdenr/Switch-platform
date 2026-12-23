"""Optional account notifications: if an account has Notification URLs, we POST a small JSON
body to each one when something happens to that account. Accounts with no URL get nothing.

Body: {"event": "bind.down", "account": "Acme", "at": "2026-12-03T04:00:00+00:00", ...details}

Events:
  bind.up / bind.down   one of their SMPP logins, or a bind we make to them, connected or dropped
  limit.reached         wholesale traffic refused by a limit you set (credit, daily/monthly caps)
  balance.low           wholesale balance fell below the low balance warning you set
"""
import logging
from datetime import timedelta

from django.conf import settings
from django.utils import timezone

from core.tenancy import use_tenant

logger = logging.getLogger(__name__)
MAX_ATTEMPTS = 6


def notify(account, event, key="", once_per_day=False, **data):
    """Queue `event` for each of the account's Notification URLs. Never raises: a notification
    must never get in the way of traffic."""
    from .models import Notification, NotificationEvent
    try:
        with use_tenant(account.tenant_id):
            urls = list(Notification.objects.filter(account_id=account.pk))
            if not urls:
                return 0
            if once_per_day:
                since = timezone.localtime().replace(hour=0, minute=0, second=0, microsecond=0)
                if NotificationEvent.objects.filter(notification__account_id=account.pk, event=event, key=key,
                                                    created_at__gte=since).exists():
                    return 0
            body = {"event": event, "account": account.title, "at": timezone.now().isoformat(timespec="seconds"),
                    **data}
            NotificationEvent.objects.bulk_create(
                [NotificationEvent(notification=n, event=event, key=key[:120], data=body, tenant_id=account.tenant_id)
                 for n in urls])
            return len(urls)
    except Exception:  # noqa: BLE001
        logger.exception("Could not queue notification %s for account %s", event, account.pk)
        return 0


def bind_changed(account, bind, bound, error=""):
    data = {"bind": bind.title, "username": getattr(bind, "username", "")}
    if error:
        data["error"] = str(error)[:200]
    return notify(account, "bind.up" if bound else "bind.down", **data)


def push_notifications(limit=200):
    """POST queued events. Called by the forward_pending worker. Retries: 1, 2, 4, 8, 16 min."""
    import requests

    from core.environment import customer_url_problem

    from .models import NotificationEvent
    now = timezone.now()
    from django.db.models import Q
    # The retry wait is in the query, so events waiting to retry can't hide newer ones behind them.
    ready = Q(attempts=0) | Q(last_attempt_at__isnull=True)
    for n in range(1, MAX_ATTEMPTS):
        ready |= Q(attempts=n, last_attempt_at__lte=now - timedelta(minutes=2 ** (n - 1)))
    qs = (NotificationEvent.objects.filter(sent_at__isnull=True, attempts__lt=MAX_ATTEMPTS).filter(ready)
          .select_related("notification"))
    from core.backoff import Round, fair, host_of
    qs = fair(qs, "notification_id", "created_at", limit=limit)  # every webhook gets a turn
    rnd = Round()
    done = 0
    for e in qs:
        key = host_of(e.notification.url)
        if rnd.skip(key):
            continue  # that server is down or busy: its events wait, everyone else's go
        e.attempts += 1
        e.last_attempt_at = now
        try:
            blocked = customer_url_problem(e.notification.url)  # #350
            if blocked:
                raise requests.RequestException(blocked)
            r = requests.post(e.notification.url, json=e.data, timeout=settings.FORWARD_TIMEOUT,
                              allow_redirects=False)
            ok, err = 200 <= r.status_code < 300, f"HTTP {r.status_code}"
        except requests.RequestException as ex:
            ok, err = False, f"{type(ex).__name__}: {ex}"
            rnd.done(key, True)
        else:
            rnd.done(key)
        e.sent_at, e.last_error = (now, "") if ok else (None, err[:200])
        e.save(update_fields=["attempts", "last_attempt_at", "sent_at", "last_error"])
        done += 1
    return done
