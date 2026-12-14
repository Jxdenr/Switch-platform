"""Web side of bind captures: hand a job to the capture agent, pick up the result, expire files.

The web app never runs tcpdump itself. It writes a job into the shared spool folder
(settings.CAPTURE_DIR) and the capture agent (captures/agent.py, its own container) does the rest.
"""
import ipaddress
import json
import os
from datetime import datetime, timedelta, timezone as dt_tz
from pathlib import Path

from django.conf import settings
from django.utils import timezone

from .models import Capture

DURATIONS = [(60, "1 minute"), (120, "2 minutes"), (300, "5 minutes"), (600, "10 minutes")]
# If the agent hasn't picked a job up after this long, it probably isn't running on the server.
AGENT_GRACE = timedelta(seconds=45)


def root():
    return Path(settings.CAPTURE_DIR)


def file_path(capture):
    return root() / "files" / f"{capture.token.hex}.pcap"


def bind_model(kind):
    from crm.models import ClientSmsc, Smsc, SmppUser
    from wholesale.models import VendorBind
    return {"smpp-user": SmppUser, "smsc": Smsc, "vendor-bind": VendorBind, "client-smsc": ClientSmsc}[kind]


def bind_for(capture):
    return bind_model(capture.kind).objects.filter(pk=capture.bind_id).first()


def _ips(text):
    out = []
    for part in (text or "").split(","):
        try:
            out.append(str(ipaddress.ip_address(part.strip())))
        except ValueError:
            continue
    return out


def _host(bind):
    return (getattr(bind, "host", None) or bind.ip).strip()


def job_for(capture, bind):
    """What the agent needs, and nothing more (no passwords)."""
    if capture.side == "in":
        ips = _ips(bind.ip)
        # Platform-level check across every portal (unscoped on purpose): may a connection that
        # never logs in during the capture be counted as this bind's? Only if no other SMPP user
        # anywhere lists one of the same IPs.
        from crm.models import SmppUser
        others = SmppUser.unscoped.exclude(pk=bind.pk).exclude(ip="").values_list("ip", flat=True)
        shared = {ip for o in others for ip in _ips(o)}
        job = {"side": "in", "port": settings.SMPP_SERVER_PORT, "peer_ips": ips, "peer_host": "",
               "exclusive": bool(ips) and not shared & set(ips)}
    else:
        host = _host(bind)
        from crm.models import ClientSmsc, Smsc
        from wholesale.models import VendorBind
        same = (Smsc.unscoped.filter(ip__iexact=host, port=bind.port).count()
                + VendorBind.unscoped.filter(host__iexact=host, port=bind.port).count()
                + ClientSmsc.unscoped.filter(host__iexact=host, port=bind.port).count())
        job = {"side": "out", "port": bind.port, "peer_ips": [], "peer_host": host, "exclusive": same <= 1}
    job.update(id=capture.token.hex, seconds=capture.seconds, system_id=bind.username,
               hide_passwords=capture.hide_passwords, hide_text=capture.hide_text,
               keep_hours=settings.CAPTURE_KEEP_HOURS)
    return job


def start(user, kind, bind, seconds, hide_passwords, hide_text):
    capture = Capture.objects.create(
        account=bind.account, kind=kind, bind_id=bind.pk, bind_label=str(bind)[:200], seconds=seconds,
        hide_passwords=hide_passwords, hide_text=hide_text, requested_by=user)
    jobs = root() / "jobs"
    jobs.mkdir(parents=True, exist_ok=True)
    tmp = jobs / f"{capture.token.hex}.tmp"
    tmp.write_text(json.dumps(job_for(capture, bind)))
    os.replace(tmp, jobs / f"{capture.token.hex}.json")
    return capture


def agent_missing(capture):
    """True when the job has sat untouched long enough that the agent can't be running."""
    return (capture.status == Capture.QUEUED and timezone.now() - capture.created_at > AGENT_GRACE
            and (root() / "jobs" / f"{capture.token.hex}.json").exists())


def refresh(capture):
    """Pick up the agent's result for a capture that is still waiting or running."""
    expire(capture)
    if not capture.active:
        return capture
    state_file = root() / "state" / f"{capture.token.hex}.json"
    try:
        state = json.loads(state_file.read_text())
    except (OSError, ValueError):
        return capture
    if state.get("state") == "running" and capture.status == Capture.QUEUED:
        capture.status = Capture.RUNNING
        capture.save(update_fields=["status"])
    elif state.get("state") == "failed":
        capture.status, capture.error = Capture.FAILED, (state.get("error") or "")[:300]
        capture.finished_at = timezone.now()
        capture.save(update_fields=["status", "error", "finished_at"])
    elif state.get("state") == "done":
        from .explain import explain
        facts = state.get("facts") or {}
        finished = datetime.fromtimestamp(facts.get("finished") or timezone.now().timestamp(), dt_tz.utc)
        capture.facts, capture.packets = facts, facts.get("packets", 0)
        capture.file_size = state.get("size", 0)
        capture.finished_at = finished
        capture.expires_at = finished + timedelta(hours=settings.CAPTURE_KEEP_HOURS)
        bind = bind_for(capture)
        result = explain(capture, bind, facts) if bind else {"verdict": "unclear", "headline": "This bind has since been deleted."}
        capture.verdict, capture.headline = result["verdict"], result["headline"][:300]
        capture.status = Capture.DONE
        capture.save()
    return capture


def delete_file(capture):
    file_path(capture).unlink(missing_ok=True)
    (root() / "files" / f"{capture.token.hex}.expires").unlink(missing_ok=True)
    (root() / "jobs" / f"{capture.token.hex}.json").unlink(missing_ok=True)
    if capture.status != Capture.FAILED:
        capture.status = Capture.DELETED
    capture.save(update_fields=["status"])


def expire(capture):
    if capture.status == Capture.DONE and capture.expires_at and capture.expires_at <= timezone.now():
        delete_file(capture)
