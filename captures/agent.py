"""Capture agent: runs tcpdump for the portal's "Capture this bind" button.

Runs in its own small container (see docker-compose.yml, service `capture`) with the host's
network and the NET_RAW permission tcpdump needs. It has no database access and no secrets:
the web app leaves a job file in the shared spool folder, this picks it up, captures, cuts the
capture down to that one bind (captures/pcap.py), masks what was asked, deletes the raw file and
leaves the result for the web app.

Spool folder (CAPTURE_DIR, default /captures):
  jobs/<id>.json    written by the web app
  state/<id>.json   written here: running / done / failed, plus the facts
  files/<id>.pcap   the finished capture
  work/<id>.raw     the raw capture, deleted as soon as it is processed

Run: python -m captures.agent
"""
import fcntl
import ipaddress
import json
import logging
import os
import re
import signal
import socket
import struct
import subprocess
import threading
import time
from pathlib import Path

from captures import pcap

log = logging.getLogger("capture-agent")

ROOT = Path(os.environ.get("CAPTURE_DIR", "/captures"))
MAX_SECONDS = 600
MAX_PACKETS = int(os.environ.get("CAPTURE_MAX_PACKETS", "200000"))
MAX_RUNNING = int(os.environ.get("CAPTURE_MAX_RUNNING", "3"))
JOB_ID = re.compile(r"^[0-9a-f]{32}$")
HOSTNAME = re.compile(r"^(?=.{1,253}$)[A-Za-z0-9](?:[A-Za-z0-9-]{0,62})(?:\.[A-Za-z0-9-]{1,63})*$")


def dirs():
    for d in ("jobs", "state", "files", "work"):
        (ROOT / d).mkdir(parents=True, exist_ok=True)


def write_json(path, data):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data))
    os.replace(tmp, path)


def default_interface():
    """The interface the default route uses: where traffic to and from the internet passes."""
    try:
        for line in Path("/proc/net/route").read_text().splitlines()[1:]:
            parts = line.split()
            if parts[1] == "00000000":
                return parts[0]
    except OSError:
        pass
    return "any"


def interface_ips(iface):
    ips = []
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        raw = fcntl.ioctl(s.fileno(), 0x8915, struct.pack("256s", iface[:15].encode()))  # SIOCGIFADDR
        ips.append(socket.inet_ntoa(raw[20:24]))
    except OSError:
        pass
    try:
        for line in Path("/proc/net/if_inet6").read_text().splitlines():
            parts = line.split()
            if parts[-1] == iface:
                ips.append(str(ipaddress.IPv6Address(bytes.fromhex(parts[0]))))
    except (OSError, ValueError):
        pass
    return ips


def validate(job):
    """Check every value before it goes near tcpdump. Returns the job, cleaned."""
    if not JOB_ID.match(str(job.get("id", ""))):
        raise ValueError("bad job id")
    seconds = int(job["seconds"])
    port = int(job["port"])
    if not 5 <= seconds <= MAX_SECONDS or not 1 <= port <= 65535:
        raise ValueError("bad duration or port")
    if job["side"] not in ("in", "out"):
        raise ValueError("bad side")
    ips = [str(ipaddress.ip_address(x)) for x in job.get("peer_ips", [])][:20]
    host = job.get("peer_host") or ""
    if job["side"] == "out":
        if host:
            if not HOSTNAME.match(host):
                ips.append(str(ipaddress.ip_address(host)))
            else:
                try:
                    ips.append(str(ipaddress.ip_address(host)))
                except ValueError:
                    ips += sorted({a[4][0] for a in socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)})
        if not ips:
            raise ValueError("no address to capture")
    sid = str(job.get("system_id", ""))[:16]
    return {**job, "seconds": seconds, "port": port, "peer_ips": sorted(set(ips)), "system_id": sid}


def bpf(job):
    """The tcpdump filter. Built only from validated IPs and an int port."""
    f = f"tcp port {job['port']}"
    if job["peer_ips"]:
        f += " and (" + " or ".join(f"host {ip}" for ip in job["peer_ips"]) + ")"
    return f


def run(job_path):
    job_id = job_path.stem
    state_path = ROOT / "state" / f"{job_id}.json"
    raw = ROOT / "work" / f"{job_id}.raw"
    out = ROOT / "files" / f"{job_id}.pcap"
    try:
        job = validate(json.loads(job_path.read_text()))
        iface = os.environ.get("CAPTURE_INTERFACE") or default_interface()
        started = time.time()
        write_json(state_path, {"state": "running", "started": started, "interface": iface})
        cmd = ["tcpdump", "-i", iface, "-n", "-s", "0", "-U", "-Z", "root", "-c", str(MAX_PACKETS),
               "-w", str(raw), bpf(job)]
        proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        try:
            _, err = proc.communicate(timeout=job["seconds"])
        except subprocess.TimeoutExpired:
            proc.send_signal(signal.SIGINT)  # lets tcpdump finish writing the file
            _, err = proc.communicate(timeout=15)
        if not raw.exists():
            raise RuntimeError("tcpdump didn't start: " + (err or b"").decode(errors="replace")[-300:])
        rule = pcap.Rule(side=job["side"], port=job["port"], system_id=job["system_id"],
                         peer_ips=job["peer_ips"], exclusive=bool(job.get("exclusive")),
                         local_ips=interface_ips(iface) if job["side"] == "in" else [])
        if job["side"] == "out":
            # For our outgoing binds the filter matched the peer, so their IPs are the "server" side.
            rule.peer_ips = job["peer_ips"]
        facts = pcap.process(raw, out, rule, salt=job_id, hide_passwords=bool(job.get("hide_passwords", True)),
                             hide_text=bool(job.get("hide_text", True)))
        facts.update(started=started, finished=time.time(), interface=iface, our_ips=interface_ips(iface),
                     truncated=facts["seen_packets"] >= MAX_PACKETS, peer_ips=job["peer_ips"])
        keep = min(float(job.get("keep_hours", 24)), 24 * 7)
        (ROOT / "files" / f"{job_id}.expires").write_text(str(facts["finished"] + keep * 3600))
        write_json(state_path, {"state": "done", "facts": facts, "size": out.stat().st_size})
    except Exception as e:  # noqa: BLE001 - every failure is reported back to the portal
        log.exception("capture %s failed", job_id)
        write_json(state_path, {"state": "failed", "error": str(e)[:300]})
    finally:
        raw.unlink(missing_ok=True)   # the raw capture can hold other binds' traffic: never keep it
        job_path.unlink(missing_ok=True)


def sweep(now=None):
    """Delete finished captures past their expiry, and anything stray."""
    now = now or time.time()
    for f in (ROOT / "files").glob("*.pcap"):
        expiry = ROOT / "files" / f"{f.stem}.expires"
        try:
            expires = float(expiry.read_text()) if expiry.exists() else f.stat().st_mtime + 86400
        except ValueError:
            expires = 0
        if expires < now:
            f.unlink(missing_ok=True)
            expiry.unlink(missing_ok=True)
    for f in (ROOT / "work").glob("*"):
        if f.stat().st_mtime < now - 3600:
            f.unlink(missing_ok=True)
    for f in (ROOT / "state").glob("*.json"):
        if f.stat().st_mtime < now - 40 * 86400:
            f.unlink(missing_ok=True)


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    dirs()
    running, last_sweep = {}, 0
    log.info("capture agent watching %s", ROOT)
    while True:
        for job_id, t in list(running.items()):
            if not t.is_alive():
                running.pop(job_id)
        for job_path in sorted((ROOT / "jobs").glob("*.json"), key=lambda p: p.stat().st_mtime):
            if len(running) >= MAX_RUNNING:
                break
            if job_path.stem in running or not JOB_ID.match(job_path.stem):
                continue
            t = threading.Thread(target=run, args=(job_path,), daemon=True)
            running[job_path.stem] = t
            t.start()
        if time.time() - last_sweep > 60:
            sweep()
            last_sweep = time.time()
        time.sleep(1)


if __name__ == "__main__":
    main()
