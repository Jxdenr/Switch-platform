"""One bind, two streams (Jaden, 2026-12-17).

A Supplier such as MMD sends everything on ONE SMPP bind. Each SMS lands in one stream, decided by the number
it is for, never by which login it came on:

* **Our numbers**: the number is in a billing group we hold (e.g. a block of 1,000 Egypt numbers). It is stored
  as an inbound record (sms.Message), passed to the Client it's allocated to, and the Supplier pays us their
  revenue share for it (billing group rate, else their Money in rate card). Blocks marked "Own use" are ours:
  Money in, no Money out.
* **Wholesale**: any other number. If the Supplier's account has "Carry their SMS to numbers that aren't ours"
  (Account.sms_onward) on, it goes to the outbound SMS router (wholesale.engine) and is carried on to a Client
  at their outbound price. Otherwise, or when there is no price or no route for it, it is sent back with the
  Supplier's send-back code and only counted (SentBack), which keeps the records to real messages.

The overall view per Supplier, with filters for each stream, is the Supplier traffic page (sms/traffic.py).
Calls already work this way: voice/routing.py checks our numbers first, then carries on (Account.voice_onward).
"""
from crm.models import SmppUser
from inventory.models import Number
from inventory.services import normalise

ROK = 0x00


def is_ours(tenant_id, destination):
    """Is this number in one of this portal's billing groups?"""
    return Number.unscoped.filter(number=normalise(destination), tenant_id=tenant_id).exists()


def smpp_submit(user_id, body):
    """One submit_sm from a Supplier login (numbers or outbound role). Returns (command_status, our message id)."""
    from .routing import receive
    from .smpp_server import parse_submit
    from core.hotcache import cached
    u = cached("smpp_login", user_id, lambda: SmppUser.unscoped.select_related("account", "wholesale").get(pk=user_id),
               shared=True)
    fields = parse_submit(body)
    carries_on = u.role == SmppUser.WHOLESALE or u.account.sms_onward
    test_bind = u.role == SmppUser.WHOLESALE and getattr(getattr(u, "wholesale", None), "test_mode", False)
    if test_bind:  # a test bind never touches real numbers: everything stays a simulated outbound message
        return _wholesale(u, body, fields)
    if not carries_on or is_ours(u.tenant_id, fields["destination"]):
        return _ours(receive(smpp_username=u.username, channel="smpp", **fields))
    return _wholesale(u, body, fields)


def _wholesale(u, body, fields):
    from .routing import receive
    from wholesale import engine, pdu as wpdu
    try:
        raw = wpdu.parse_submit_raw(body)
    except (ValueError, IndexError):
        return 0x08, ""  # ESME_RSYSERR, as before
    # A numbers login (role Supplier) sends back what the router can't take, like any number that isn't ours.
    # An outbound login keeps the router's own refusal codes and records, as it always has.
    res = engine.accept(u.account, raw, smpp_user=u, send_back=u.role == SmppUser.SUPPLIER)
    if res.send_back:
        return _ours(receive(smpp_username=u.username, channel="smpp", **fields))
    if res.status == ROK and res.message.test:
        engine.simulate_test(res.message)
    return res.status, (res.message.message_id if res.status == ROK else "")


def _ours(msg):
    status = int(msg.supplier_code.partition(":")[2], 16)
    return status, (str(msg.uuid) if status == ROK else "")
