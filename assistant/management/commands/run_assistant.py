"""Answers AI help chats. Run as a long-lived service: `manage.py run_assistant --loop`."""
import logging
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from django.core.management.base import BaseCommand
from django.db import connection

logger = logging.getLogger("assistant")

# Chats answered at the same time. One answer can take minutes (several tool calls, slow API, retries);
# answered one by one, a single long chat held up every other portal's chats and the Telegram bots.
WORKERS = int(os.environ.get("ASSISTANT_WORKERS", "4"))


class Command(BaseCommand):
    help = "Answer AI help chats that are waiting for a reply."

    def add_arguments(self, parser):
        parser.add_argument("--loop", action="store_true", help="Keep running, checking every second.")

    def handle(self, *args, **opts):
        from core import monitor
        from core.dbhealth import heal

        from assistant import engine, telegram
        if opts["loop"]:
            monitor.started("assistant")
        self.busy, self.lock = set(), threading.Lock()
        pool = ThreadPoolExecutor(max_workers=WORKERS, thread_name_prefix="ai-help") if opts["loop"] else None
        last_briefing = 0.0
        while True:
            done = 0
            # Each step on its own: Telegram being down (or one bad bot) must not stop web chats, and the
            # other way round.
            steps = [("Database reconnect", heal), ("Telegram", telegram.poll)]
            if time.monotonic() - last_briefing >= 60:
                last_briefing = time.monotonic()
                steps.append(("Briefings", telegram.briefings))
            steps.append(("Chats", lambda: self.answer_chats(engine, pool)))
            for label, step in steps:
                try:
                    done += step() or 0
                except Exception:  # noqa: BLE001
                    if not opts["loop"]:
                        raise
                    logger.exception("AI help step %s failed", label)
            if not opts["loop"]:
                self.stdout.write(f"Answered {done} chats.")
                return
            try:
                monitor.beat("assistant", "" if engine.configured() else "No ANTHROPIC_API_KEY: AI help is off")
            except Exception:  # noqa: BLE001
                logger.exception("Heartbeat failed")
            if not done:
                time.sleep(2)

    def answer_chats(self, engine, pool):
        if pool is None:  # one-off run: answer in this thread
            n = 0
            for pk in engine.pending():
                engine.answer(pk)
                n += 1
            return n
        with self.lock:
            free = WORKERS - len(self.busy)
            if free <= 0:
                return 0
            todo = [pk for pk in engine.pending(limit=WORKERS + len(self.busy)) if pk not in self.busy][:free]
            self.busy.update(todo)
        for pk in todo:
            pool.submit(self.answer_one, engine, pk)
        return len(todo)

    def answer_one(self, engine, pk):
        try:
            engine.answer(pk)
        except Exception:  # noqa: BLE001 - engine.answer records its own failures; this is a last resort
            logger.exception("AI help chat %s failed", pk)
        finally:
            with self.lock:
                self.busy.discard(pk)
            connection.close()  # this thread's own database connection
