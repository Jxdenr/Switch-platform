"""Synthetic mod_xml_curl and mod_json_cdr clients for the disposable Compose soak."""
import http.client
import json
import math
import time
import uuid
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlencode

from django.conf import settings
from django.core.management import call_command
from django.db import DatabaseError, connection

from core.models import Tenant
from crm.models import Account
from voice.management.commands.voice_test_setup import ANSWERED, CARRIED, NOT_OURS, PORTAL
from voice.models import ActiveCall, Call

MARKER = "SOAK: restart the voice database now"
TARGETS = (ANSWERED, CARRIED, NOT_OURS)


def route_ok(expected, outcome, state, crossed_restart=False):
    """A DB poll can lag recovery. Require the exact normal route or a clean outage refusal."""
    return outcome == expected or (outcome == "refused" and (
        state == "outage" or (state == "steady" and crossed_restart)))


def setup_outcome(number, actions, variables):
    """Check the actual destinations and failover order seeded by voice_test_setup."""
    bridges = [data for app, data in actions if app == "bridge"]
    responses = [data.partition(" ")[0] for app, data in actions if app == "respond"]
    if not bridges:
        if responses == ["503"] and variables.get("sip_rh_Reason") == "Q.850;cause=34":
            return "refused"
        return "http-200"
    client = f"sofia/external/{number}@127.0.0.1:5092"
    dead = f"sofia/external/{number}@127.0.0.1:5999"
    if not responses:
        if bridges == [client] and "switch_onward_supplier" not in variables:
            return "direct"
        if bridges == [dead, client] and "switch_onward_supplier" in variables:
            return "carried"
    return "wrong-bridge"


def post(host, path, data, content_type):
    client = http.client.HTTPConnection(host, 8000, timeout=4)
    try:
        client.request("POST", path + "?" + urlencode({"token": settings.INGEST_TOKEN}), data,
                       {"Content-Type": content_type, "Host": "localhost"})
        response = client.getresponse()
        return response.status, response.read()
    except (OSError, http.client.HTTPException):
        return 0, b""
    finally:
        client.close()


def setup_call(key, number):
    start = time.monotonic()
    fields = {
        "section": "dialplan", "Unique-ID": key, "Hunt-Context": "public",
        "Hunt-Destination-Number": number, "Hunt-Caller-ID-Number": "447700900123",
        "Hunt-Network-Addr": "127.0.0.1",
    }
    actions = []
    # The pretend dead Client fails. Follow its internal retry before checking both bridges.
    for _ in range(2):
        status, xml = post("voiceapi", "/api/voice/dialplan/", urlencode(fields), "application/x-www-form-urlencoded")
        if status != 200:
            break
        try:
            step = [(a.get("application"), a.get("data", "")) for a in ET.fromstring(xml).iter("action")]
        except ET.ParseError:
            break
        if actions and any(app == "respond" for app, _ in step):
            # The dead leg failed and the retry was refused. There was no answer.
            actions = step
            break
        actions.extend(step)
        if not step or step[-1] != ("transfer", f"{number} XML onward"):
            break
        fields.update({"Hunt-Context": "onward", "variable_switch_next": dict(step)["set"].partition("=")[2]})
    elapsed = time.monotonic() - start
    variables = dict(data.split("=", 1) for app, data in actions if app == "set" and "=" in data)
    bridges = sum(app == "bridge" for app, _ in actions)
    outcome = setup_outcome(number, actions, variables) if status == 200 else f"http-{status}"
    now = int(time.time())
    cdr = dict(uuid=key, destination_number=number, caller_id_number="447700900123",
               sip_network_ip="127.0.0.1", start_epoch=now, end_epoch=now + 1,
               duration=1, billsec=int(bool(bridges)), switch_sip_code=200 if bridges else 503)
    if bridges:
        cdr["answer_epoch"] = now
    for name in ("switch_onward_supplier", "switch_onward_client"):
        if name in variables:
            cdr[name] = variables[name]
    return elapsed, outcome, json.dumps({"variables": cdr})


def ingest(body):
    return post("web", "/ingest/freeswitch/", body, "application/json")[0] == 200


def db_ready():
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
        return True
    except DatabaseError:
        connection.close()
        return False


def run(seconds, stdout):
    connection.close()  # the SMS phase restarted PostgreSQL
    call_command("voice_test_setup", verbosity=0)
    portal = Tenant.objects.get(name=PORTAL)
    Account.unscoped.filter(tenant=portal, title="Pretend carrier").update(voice_channels_in=500)
    Account.unscoped.filter(tenant=portal, title="Pretend client").update(voice_channels=500)
    prefix = uuid.uuid4().hex + "-"
    seconds = max(20, seconds)
    expected = {ANSWERED: "direct", CARRIED: "carried", NOT_OURS: "refused"}
    samples, results, records = defaultdict(list), [], {}
    down = back = None
    start = time.monotonic()
    restart = start + seconds / 3
    sent = False
    observed_active = False

    def call(key, number, state):
        elapsed, outcome, body = setup_call(key, number)
        finished = time.monotonic()
        time.sleep(1)
        posted = time.monotonic()
        return key, number, state, elapsed, outcome, finished, posted, body, ingest(body)

    with ThreadPoolExecutor(max_workers=96) as pool:
        tick = 0
        while time.monotonic() < start + seconds or (back and time.monotonic() < back + 10):
            now = time.monotonic()
            if now >= restart and not sent:
                observed_active = ActiveCall.unscoped.filter(uuid__startswith=prefix).exists()
                stdout.write(MARKER)
                stdout.flush()
                sent = True
            if sent and back is None:
                ready = db_ready()
                if not ready and down is None:
                    down = time.monotonic()
                elif ready and down is not None:
                    back = time.monotonic()
            state = "recovery" if back else "outage" if down else "steady"
            # Add a simultaneous burst before the restart while continuing the regular stream.
            for _ in range(21 if tick == 40 else 1):
                i = len(results)
                results.append(pool.submit(call, prefix + str(i), TARGETS[i % 3], state))
            tick += 1
            time.sleep(max(0, start + tick / 20 - time.monotonic()))

        retries, outage_posts = {}, 0
        wrong, bad_setup, slow = Counter(), Counter(), 0
        db_errors = 0
        recovered = set()
        for job in results:
            key, number, state, elapsed, outcome, finished, posted, body, ok = job.result()
            samples[state].append(elapsed)
            slow += elapsed >= 4
            records[key] = body
            if not ok:
                retries[key] = body
            if down and back and down <= posted < back:
                outage_posts += 1
            if outcome == "http-500" and sent and finished >= restart and back and finished - elapsed < back:
                db_errors += 1
            elif outcome.startswith("http-"):
                bad_setup[outcome] += 1
            elif not route_ok(expected[number], outcome, state,
                              crossed_restart=bool(down and restart <= finished and (not back or finished - elapsed < back))):
                wrong[state, outcome] += 1
            if back and state == "recovery" and finished <= back + 10 and outcome == expected[number]:
                recovered.add(number)
        # Check the first pass before replay can conceal a falsely acknowledged write.
        initial = set(Call.unscoped.filter(uuid__startswith=prefix).values_list("uuid", flat=True))
        missing = records.keys() - retries.keys() - initial
        # Accelerate mod_json_cdr retries, then replay a stored call separately. Never race
        # the duplicate against the same UUID's first successful delivery.
        acknowledged = list(pool.map(ingest, retries.values()))
        replayed = ingest(records[next(iter(records))])

    for state, times in samples.items():
        p95 = sorted(times)[math.ceil(len(times) * .95) - 1]
        stdout.write(f"Voice {state}: {len(times)} setups, p95 {1000*p95:.1f} ms")
    stored = Counter(Call.unscoped.filter(uuid__startswith=prefix).values_list("uuid", flat=True))
    stuck = ActiveCall.unscoped.filter(uuid__startswith=prefix).count()
    stdout.write(f"Voice CDRs: {len(records)} expected, {outage_posts} posted during outage, "
                 f"{len(retries)} retries, {len(stored)} stored, {stuck} stuck")
    return [
        ("voice:restart", bool(down and back and samples["outage"] and outage_posts), "no observed voice outage or CDR"),
        ("voice:db-500", not db_errors, f"{db_errors} dialplan HTTP 500s across the database restart"),
        ("voice:setup", not bad_setup, f"invalid dialplan responses: {dict(bad_setup)}"),
        ("voice:routes", not wrong, f"wrong voice outcomes: {dict(wrong)}"),
        ("voice:latency", not slow, f"{slow} setups took 4 s or more"),
        ("voice:recovery", recovered == set(TARGETS), "voice routes did not recover within 10 s"),
        ("voice:active", observed_active and not stuck, f"active observed={observed_active}, stuck={stuck}"),
        ("voice:ack", not missing, f"{len(missing)} CDRs acknowledged but missing before replay"),
        ("voice:cdr", replayed and all(acknowledged) and stored == Counter(records.keys()), "missing, duplicate or unacknowledged CDR"),
    ]
