"""Answers AI help chats. Run as a long-lived service: `manage.py run_assistant --loop`."""
import logging
import time

from django.core.management.base import BaseCommand

logger = logging.getLogger("assistant")


class Command(BaseCommand):
    help = "Answer AI help chats that are waiting for a reply."

    def add_arguments(self, parser):
        parser.add_argument("--loop", action="store_true", help="Keep running, checking every second.")

    def handle(self, *args, **opts):
        from core import monitor

        from assistant import engine, telegram
        if opts["loop"]:
            monitor.started("assistant")
        last_briefing = 0.0
        while True:
            done = 0
            try:
                from core.dbhealth import heal
                heal()  # reconnect after a database restart (otherwise stuck until we restart)
                done += telegram.poll()  # questions and links from Telegram chats
                if time.monotonic() - last_briefing >= 60:
                    last_briefing = time.monotonic()
                    telegram.briefings()
                for pk in engine.pending():
                    engine.answer(pk)
                    done += 1
            except Exception:  # noqa: BLE001
                if not opts["loop"]:
                    raise
                logger.exception("AI help loop failed; trying again in 5 seconds")
                time.sleep(5)
                continue
            if not opts["loop"]:
                self.stdout.write(f"Answered {done} chats.")
                return
            monitor.beat("assistant", "" if engine.configured() else "No ANTHROPIC_API_KEY: AI help is off")
            if not done:
                time.sleep(2)
