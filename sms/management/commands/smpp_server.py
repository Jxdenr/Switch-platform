"""Run the built-in SMPP server (suppliers and clients bind to us here)."""
import asyncio
import logging

from django.conf import settings
from django.core.management.base import BaseCommand

from core import monitor
from crm.models import ClientSmsc, SmppUser
from sms.smpp_server import SmppServer


class Command(BaseCommand):
    help = "Run the SMPP server that suppliers and clients bind to."

    def add_arguments(self, p):
        p.add_argument("--port", type=int, default=settings.SMPP_SERVER_PORT)

    def handle(self, *a, **o):
        logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
        from monitor.events import record
        for u in SmppUser.objects.filter(bound=True):
            record("smpp_user", u, "down", "Our SMPP server restarted, so every connection to it was closed. "
                                           "They normally reconnect within a minute.")
        SmppUser.objects.update(bound=False)  # nobody is bound until they connect to this process
        for c in ClientSmsc.objects.filter(bound=True):
            record("client_smsc", c, "down", "Our SMPP server restarted, so our bind to their server was closed. "
                                             "It reconnects within a minute.")
        ClientSmsc.objects.update(bound=False)

        async def main():
            await SmppServer(settings.SMPP_SERVER_HOST, o["port"], push_clients=True).start()
            asyncio.get_running_loop().create_task(monitor.beat_forever("smpp"))
            await asyncio.Event().wait()

        asyncio.run(main())
