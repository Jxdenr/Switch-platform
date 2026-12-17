"""Check one connection, the way we would by hand right after adding a carrier.

Reads settings and state only: it sends no SMS and opens no binds, so it is safe on the live copy.
Each finding is (level, text, lesson): level "ok", "warn" or "fail"; lesson the number of the entry in
docs/connection-lessons.md that taught us to look, or "".

    from core.connection_check import check_account
    for kind, obj, findings in check_account(account): ...

Used by `manage.py check_connection`.
"""
from datetime import timedelta

from django.conf import settings
from django.utils import timezone

OK, WARN, FAIL = "ok", "warn", "fail"
SMPP_ID_MAX, SMPP_PW_MAX = 16, 8


def _lengths(out, username, password, system_type=""):
    if len(username or "") > SMPP_ID_MAX:
        out.append((FAIL, f"System ID is {len(username)} characters; SMPP allows {SMPP_ID_MAX}.", "3"))
    if len(password or "") > SMPP_PW_MAX:
        out.append((FAIL, f"Password is {len(password)} characters; SMPP allows {SMPP_PW_MAX}. Many platforms cut "
                          "it silently, so the login fails on one side only.", "3"))
    if not password:
        out.append((FAIL, "No password set.", "3"))
    if len(system_type or "") > 13:
        out.append((FAIL, "System type is longer than SMPP's 13 characters.", "3"))


def _history(out, kind, obj, days=7):
    from monitor.models import BindEvent
    since = timezone.now() - timedelta(days=days)
    events = BindEvent.unscoped.filter(kind=kind, bind_id=obj.pk, at__gte=since)
    refused = list(events.filter(event=BindEvent.REFUSED)[:3])
    ups = events.filter(event=BindEvent.UP).count()
    if refused:
        r = refused[0]
        out.append((WARN, f"{events.filter(event=BindEvent.REFUSED).count()} refused login(s) in {days} days, latest "
                          f"{timezone.localtime(r.at):%d %b %H:%M} from {r.ip or '?'}: {r.reason} {r.code}".strip(), "4"))
    if not ups and not getattr(obj, "bound", False):
        out.append((WARN, f"Never connected in the last {days} days.", "4"))


def _numbers(out, account, channel="sms"):
    from inventory.models import Allocation
    held = Allocation.unscoped.filter(client=account, channel=channel, ends_at__isnull=True).count()
    if not held:
        out.append((WARN, f"No {channel.upper()} numbers allocated to this Client yet, so nothing will reach them.", ""))
    else:
        out.append((OK, f"{held} {channel.upper()} number(s) allocated.", ""))


def _supplier(out, account):
    from inventory.models import BillingGroup
    from sms import refusals
    out.append((OK, f"Numbers that aren't ours are sent back with {refusals.smpp_code(account)} on SMPP and "
                     f"{refusals.http_code(account)} on HTTP. Confirm with the Supplier this is the code their system "
                     "re-routes on.", "5"))
    if not BillingGroup.unscoped.filter(supplier=account).exists() and not account.sms_onward:
        out.append((WARN, "No billing group (numbers) for this Supplier, so every SMS they send will be sent back.", "1"))


def check_smpp_user(u):
    """They bind to our SMPP server (port 2775)."""
    from core.iplock import entries
    out = []
    if not u.enabled:
        out.append((FAIL, "Login is switched off.", ""))
    _lengths(out, u.username, u.password, u.system_type)
    ips = entries(u.ip)
    if not ips:
        level = FAIL if settings.SMPP_ONLY_KNOWN_IPS else WARN
        out.append((level, "No allowed IPs written on this login." + (
            " Port 2775 only answers listed IPs, so they can't connect." if settings.SMPP_ONLY_KNOWN_IPS else
            " Anyone with the password can bind; add their IPs."), ""))
    else:
        out.append((OK, f"Allowed IPs: {', '.join(map(str, ips))}.", ""))
    if u.role == u.SUPPLIER:
        _supplier(out, u.account)
    elif u.role == u.CLIENT:
        out.append((OK, "Client login: they must bind as receiver or transceiver (transmitter is refused).", ""))
        _numbers(out, u.account)
    _history(out, "smpp_user", u)
    out.append((OK if u.bound else WARN, "Bound now." if u.bound else "Not bound now.", ""))
    return out


def check_smsc(s, jcli=None):
    """We bind out to a Supplier's server through Jasmin; their SMS reach us through Jasmin's MO route."""
    from core.environment import blocked_reason, outbound_allowed
    out = []
    if not s.enabled:
        out.append((FAIL, "Bind is switched off.", ""))
    _lengths(out, s.username, s.password, s.system_type)
    if not outbound_allowed(s.ip):
        out.append((WARN, blocked_reason(s.ip), "9"))
    out.append((OK, "On binds we make, Jasmin always answers 0x00, so this Supplier's own send-back code can't apply "
                     "here. Tell them only our numbers should be sent on this bind.", "9"))
    url = settings.JASMIN_MO_CALLBACK_URL
    host = url.split("//", 1)[-1].split("/", 1)[0].split(":", 1)[0]
    if "." not in host and host != "localhost":
        out.append((FAIL, f"Jasmin refuses the inbound URL {url}: its host needs a dot.", "9"))
    if s.needs_push:
        out.append((WARN, "Saved in the portal but not yet pushed to Jasmin (it retries every minute). If this stays, "
                          "read `docker compose logs bindstatus`.", "9"))
    try:
        j = jcli or _jcli()
    except Exception as e:  # noqa: BLE001 - reported, not raised
        out.append((FAIL, f"Can't reach Jasmin's jCli to check it: {type(e).__name__}: {e}", "9"))
    else:
        try:
            from sms.management.commands.sync_jasmin import connectors
            if "switchapp" not in j.run("httpccm -l"):
                out.append((FAIL, "Jasmin has no 'switchapp' HTTP connector, so SMS from this bind go nowhere.", "9"))
            if "DefaultRoute" not in j.run("morouter -l"):
                out.append((FAIL, "Jasmin has no default MO route, so SMS from this bind go nowhere.", "9"))
            line = connectors(j.run("smppccm -l")).get(s.connector_id, "")
            if not line:
                out.append((FAIL, f"Jasmin has no connector {s.connector_id} for this bind.", "9"))
            elif "BOUND" in line.upper():
                out.append((OK, f"Jasmin: {' '.join(line.split()[:3])}.", ""))
            else:
                out.append((WARN, f"Jasmin has the connector but it isn't bound: {' '.join(line.split()[:3])}.", ""))
        finally:
            if jcli is None:
                j.close()
    _supplier(out, s.account)
    _history(out, "smsc", s)
    return out


def _jcli():
    from sms.jcli import JCli
    return JCli(settings.JASMIN_JCLI_HOST, settings.JASMIN_JCLI_PORT, settings.JASMIN_JCLI_USER,
                settings.JASMIN_JCLI_PASSWORD)


def check_client_smsc(c):
    """We bind out to a Client's server and push their SMS as submit_sm (sms/client_push.py)."""
    from core.environment import blocked_reason, outbound_allowed
    out = []
    if not c.enabled:
        out.append((FAIL, "Bind is switched off.", ""))
    _lengths(out, c.username, c.password, c.system_type)
    if not outbound_allowed(c.host):
        out.append((WARN, blocked_reason(c.host), ""))
    if c.last_error and not c.bound:
        out.append((WARN, f"Last problem: {c.last_error}", ""))
    out.append((OK if c.bound else WARN, "Bound now." if c.bound else "Not bound now.", ""))
    out.append((WARN, "Receipts this Client sends us on this bind are acknowledged and dropped (known gap).", "6"))
    _numbers(out, c.account)
    _history(out, "client_smsc", c)
    return out


def check_http_user(h):
    """A Supplier posts SMS to /api/sms/inbound/."""
    from core.iplock import entries
    out = []
    if not h.enabled:
        out.append((FAIL, "Key is switched off.", ""))
    out.append((OK if entries(h.ip) else WARN, f"Allowed IPs: {h.ip}." if entries(h.ip) else
                "No allowed IPs: anyone with the key can send.", ""))
    out.append((OK, "HTTP Suppliers have no bind to watch: 'last used' is the only sign of life." +
                (f" Last used {timezone.localtime(h.last_used):%d %b %H:%M}." if h.last_used else " Never used."), ""))
    _supplier(out, h.account)
    return out


def check_http_endpoint(e):
    """We POST/GET each SMS to a Client's URL (forward_pending worker)."""
    from core.environment import blocked_reason, outbound_allowed
    from sms.models import Message
    out = []
    if not e.enabled:
        out.append((FAIL, "Endpoint is switched off.", ""))
    if not e.url.lower().startswith("https://"):
        out.append((WARN, "URL is plain http: SMS text crosses the internet unencrypted.", ""))
    if not outbound_allowed(e.url):
        out.append((WARN, blocked_reason(e.url), ""))
    since = timezone.now() - timedelta(days=7)
    recent = Message.unscoped.filter(http_endpoint=e, received_at__gte=since)
    bad = recent.filter(status=Message.FAILED).order_by("-received_at").first()
    if bad:
        out.append((WARN, f"{recent.filter(status=Message.FAILED).count()} SMS failing in 7 days, latest: "
                          f"{bad.client_code} {bad.last_error[:120]}", ""))
    _numbers(out, e.account)
    return out


def check_vendor_bind(b):
    """We bind out to a wholesale route Client (wholesale/router.py)."""
    from core.environment import blocked_reason, outbound_allowed
    from wholesale.models import BuyRate, Vendor
    out = []
    if not b.enabled:
        out.append((FAIL, "Bind is switched off.", ""))
    _lengths(out, b.username, b.password, b.system_type)
    if not outbound_allowed(b.host):
        out.append((WARN, blocked_reason(b.host), ""))
    v = Vendor.unscoped.filter(account=b.account).first()
    if not v or not v.enabled:
        out.append((FAIL, "This Client isn't switched on as a wholesale route, so the router won't use the bind.", ""))
    if b.account.client_kind == "numbers":
        out.append((FAIL, "Account is a numbers Client: wholesale routing only picks route Clients.", ""))
    if not BuyRate.unscoped.filter(account=b.account).exists():
        out.append((WARN, "No rates (Money out) for this route, so it can't be priced or picked.", ""))
    if b.last_error and not b.bound:
        out.append((WARN, f"Last problem: {b.last_error}", ""))
    out.append((OK if b.bound else WARN, "Bound now." if b.bound else "Not bound now.", ""))
    _history(out, "vendor_bind", b)
    return out


def check_sip(account):
    """Calls: Supplier origination IPs (how we know who sent a call) and Client termination IPs."""
    from crm.models import OriginationIp, TerminationIp
    out = [(WARN, "On live, SIP 5060 and RTP are closed in the firewall until the first voice carrier "
                  "(`manage.py voice_firewall`).", "")]
    if account.is_supplier and not OriginationIp.unscoped.filter(account=account).exists():
        out.append((FAIL, "No origination IPs: calls from this Supplier can't be matched to them.", ""))
    if account.is_client and not TerminationIp.unscoped.filter(account=account).exists():
        out.append((WARN, "No termination IPs: calls can't be sent to this Client.", ""))
    return out


def check_account(account, jcli=None):
    """Every connection of one account: [(kind, obj, findings)]."""
    from crm.models import ClientSmsc, HttpEndpoint, HttpUser, OriginationIp, SmppUser, Smsc, TerminationIp
    from wholesale.models import VendorBind
    found = []
    for u in SmppUser.unscoped.filter(account=account):
        found.append(("They bind to us (SMPP)", u, check_smpp_user(u)))
    for s in Smsc.unscoped.filter(account=account):
        found.append(("We bind to the Supplier (SMPP, Jasmin)", s, check_smsc(s, jcli)))
    for c in ClientSmsc.unscoped.filter(account=account):
        found.append(("We bind to the Client (SMPP)", c, check_client_smsc(c)))
    for h in HttpUser.unscoped.filter(account=account):
        found.append(("They post to us (HTTP)", h, check_http_user(h)))
    for e in HttpEndpoint.unscoped.filter(account=account):
        found.append(("We post to them (HTTP)", e, check_http_endpoint(e)))
    for b in VendorBind.unscoped.filter(account=account):
        found.append(("We bind to the route Client (SMPP, router)", b, check_vendor_bind(b)))
    if (OriginationIp.unscoped.filter(account=account).exists() or TerminationIp.unscoped.filter(account=account).exists()
            or account.voice_termination or getattr(account, "voice_onward", False)):
        found.append(("Calls (SIP)", account, check_sip(account)))
    return found
