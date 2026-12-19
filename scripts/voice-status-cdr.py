"""Read the eight synthetic Client failure CDRs after scripts/voice-status.py."""
import time

from core.environment import is_production
from core.models import Tenant
from core.tenancy import use_tenant
from voice.management.commands.voice_test_setup import ANSWERED, CARRIED, PORTAL
from voice.models import Call

if is_production():
    raise SystemExit("CI fixtures only")

causes = {
    404: {1: "UNALLOCATED_NUMBER"},
    480: {18: "NO_USER_RESPONSE", 19: "NO_ANSWER"},
    486: {17: "USER_BUSY"},
    503: {34: "NORMAL_CIRCUIT_CONGESTION", 41: "NORMAL_TEMPORARY_FAILURE"},
}
errors = []
with use_tenant(Tenant.objects.get(name=PORTAL)):
    deadline = time.monotonic() + 30
    for dest in (ANSWERED, CARRIED):
        for code, allowed in causes.items():
            calls = Call.objects.filter(number_called=dest, caller_id=f"447700900{code}")
            while not calls.exists() and time.monotonic() < deadline:
                time.sleep(0.5)
            call = calls.select_related("client").get()
            print(dest, code, call.sip_code, call.hangup_cause, call.hangup_cause_q850)
            if (call.sip_code != code or call.hangup_cause_q850 not in allowed
                    or call.hangup_cause != allowed[call.hangup_cause_q850] or call.billsec
                    or not call.client or call.client.title != "Pretend client"):
                errors.append((dest, code))
if errors:
    raise SystemExit(f"Unexpected Client failure CDRs: {errors}")
