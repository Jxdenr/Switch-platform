"""Background processes call beat() every 30 seconds. A process whose beat is older than STALE is
treated as stopped: the platform admin is alerted, and /health/status/ reports it."""
import asyncio
import logging
from datetime import timedelta

from django.utils import timezone

logger = logging.getLogger(__name__)
STALE = timedelta(minutes=3)
EVERY = 30


def beat(name, now=None):
    from .models import Heartbeat
    try:
        Heartbeat.objects.update_or_create(name=name, defaults={"at": now or timezone.now()})
    except Exception:
        logger.exception("Heartbeat %s failed", name)


async def beat_forever(name, every=EVERY):
    from asgiref.sync import sync_to_async
    while True:
        await sync_to_async(beat, thread_sensitive=False)(name)
        await asyncio.sleep(every)
