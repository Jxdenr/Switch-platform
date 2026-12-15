"""Run the built-in SMPP server (suppliers and clients bind to us here).

With SMPP_WORKERS above 1 (default 4), this process starts that many SMPP server processes, all
listening on the same port (SO_REUSEPORT): the kernel spreads new connections between them, so
traffic uses several CPU cores. If one of them stops, the rest are stopped too and this command
exits, so Docker restarts the whole set cleanly (and every login's connection count starts at 0).
"""
import asyncio
import logging
import os
import signal
import sys

from django.conf import settings
from django.core.management.base import BaseCommand
from django.db import connections

from core import monitor
from crm.models import ClientSmsc, SmppUser
from sms.smpp_server import SmppServer

logger = logging.getLogger("sms")


def serve(port, worker, workers):
    async def main():
        # Only the first process keeps our own binds out to clients' servers.
        await SmppServer(settings.SMPP_SERVER_HOST, port, push_clients=(worker == 0),
                         reuse_port=workers > 1).start()
        if worker == 0:
            asyncio.get_running_loop().create_task(monitor.beat_forever("smpp"))
        await asyncio.Event().wait()

    asyncio.run(main())


class Command(BaseCommand):
    help = "Run the SMPP server that suppliers and clients bind to."

    def add_arguments(self, p):
        p.add_argument("--port", type=int, default=settings.SMPP_SERVER_PORT)
        p.add_argument("--workers", type=int, default=settings.SMPP_WORKERS,
                       help="SMPP server processes sharing the port (default SMPP_WORKERS).")

    def handle(self, *a, **o):
        logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
        from monitor.events import record
        for u in SmppUser.objects.filter(bound=True):
            record("smpp_user", u, "down", "Our SMPP server restarted, so every connection to it was closed. "
                                           "They normally reconnect within a minute.")
        SmppUser.objects.update(bound=False, open_sessions=0)  # nobody is bound until they connect again
        for c in ClientSmsc.objects.filter(bound=True):
            record("client_smsc", c, "down", "Our SMPP server restarted, so our bind to their server was closed. "
                                             "It reconnects within a minute.")
        ClientSmsc.objects.update(bound=False)

        workers = max(1, o["workers"])
        if workers == 1:
            serve(o["port"], 0, 1)
            return
        connections.close_all()  # each process opens its own database connection
        children = []
        for i in range(workers):
            pid = os.fork()
            if pid == 0:
                code = 0
                try:
                    serve(o["port"], i, workers)
                except BaseException:
                    logger.exception("SMPP server process %s stopped", i)
                    code = 1
                finally:
                    os._exit(code)
            children.append(pid)
        logger.info("SMPP server: %s processes on port %s", workers, o["port"])

        def stop_all(*_):
            for pid in children:
                try:
                    os.kill(pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass

        signal.signal(signal.SIGTERM, lambda *_: (stop_all(), sys.exit(0)))
        signal.signal(signal.SIGINT, lambda *_: (stop_all(), sys.exit(0)))
        pid, status = os.wait()  # any process ending means the set is no longer whole
        logger.error("SMPP server process %s ended (status %s); stopping the others so all restart", pid, status)
        stop_all()
        sys.exit(1)
