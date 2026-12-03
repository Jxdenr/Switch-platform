"""Logging handler that copies every ERROR into the platform admin's Errors page.

Kept apart from core.monitor because Django loads logging before its apps, so this module must
not import models at import time."""
import logging
import traceback


class DbErrorHandler(logging.Handler):
    SOURCES = {"django.request": "web", "smpp": "smpp", "wholesale": "router", "sms": "worker",
               "sms.jasmin": "bindstatus", "crm": "statements"}

    def emit(self, rec):
        try:
            from . import monitor, tenancy
            source = (self.SOURCES.get(rec.name) or self.SOURCES.get(rec.name.split(".")[0]) or rec.name)
            detail = "".join(traceback.format_exception(*rec.exc_info)) if rec.exc_info else ""
            monitor.record(source, rec.getMessage(), detail,
                           "error" if rec.levelno >= logging.ERROR else "warning", tenancy.current_id())
        except Exception:  # noqa: BLE001  (logging must never break the app)
            pass
