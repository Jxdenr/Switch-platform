"""Run database work in several processes, so one busy process isn't held to one CPU core.

The router keeps every SMPP link in one process (a Client allows one bind per login), but the work it does per
message (pick a route, record the answer, match a receipt) is plain database code. With a pool, that work runs
in `workers` separate Python processes, each with its own database connection, side by side. Without one
(workers=0, as in tests), it runs on the event loop's usual helper thread, as before.

Functions sent to the pool must be plain module-level functions (they're sent by name) taking and returning
simple values or model instances.
"""
import asyncio
import functools
import logging
import multiprocessing
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool

from asgiref.sync import sync_to_async

logger = logging.getLogger("dbpool")


def _start_worker():
    import django
    django.setup()
    from core import tenancy
    tenancy.set_process_default(tenancy.ALL)  # system code, like the router itself


def _call(fn, args, kwargs):
    from django.db import close_old_connections, connection
    close_old_connections()
    try:
        return fn(*args, **kwargs)
    finally:
        if connection.in_atomic_block:  # never leave a transaction open for the next job
            connection.close()


class DbPool:
    def __init__(self, workers=0):
        self.workers = workers
        self.pool = None
        if workers > 0:
            self.pool = self._new()

    def _new(self):
        # "spawn": fresh processes that set Django up themselves, never sharing the parent's DB socket.
        return ProcessPoolExecutor(max_workers=self.workers, mp_context=multiprocessing.get_context("spawn"),
                                   initializer=_start_worker)

    async def run(self, fn, *args, **kwargs):
        if not self.pool:
            return await sync_to_async(fn)(*args, **kwargs)
        loop = asyncio.get_running_loop()
        pool = self.pool
        try:
            return await loop.run_in_executor(pool, functools.partial(_call, fn, args, kwargs))
        except BrokenProcessPool:
            # A database process died (out of memory, killed). Start a fresh set; this one job fails and its
            # caller handles that like any database error (the message stays queued and is tried again).
            if self.pool is pool:
                logger.error("A database process stopped; starting a new set")
                pool.shutdown(wait=False, cancel_futures=True)
                self.pool = self._new()
            raise

    async def warm_up(self):
        """Start every process now, so the first messages don't wait for Django to load."""
        if self.pool:
            await asyncio.gather(*(self.run(_noop) for _ in range(self.workers * 2)))

    def close(self):
        if self.pool:
            self.pool.shutdown(wait=False, cancel_futures=True)


def _noop():
    return None
