"""route_check: "if this Supplier sent an SMS to this number right now, what would happen?"

Walks the same checks, in the same order, as the live path (sms/streams.py for which stream, then
wholesale.engine._accept and engine.candidates for the router), without saving or sending anything. So the
assistant can answer "where would it go, at what margin, and what would stop it?" from the router's own
logic instead of rebuilding it from route plans and rates.
"""
from django.utils import timezone

from .tools import ToolError, _code, _plain


def _label(key):
    c = _code(key)
    return {"code": key, "label": c["label"], "meaning": c["meaning"]} if c else {"code": key}


def route_check(ctx, supplier_id, number, sender=""):
    from crm.models import Account, SmppUser
    from inventory.services import destination_ok, normalise
    from sms import refusals
    from sms.streams import is_ours
    from wholesale import engine
    from wholesale.models import BuyRate, Customer, SellRate, VendorBind

    if ctx.is_client or not ctx.can("wholesale"):
        raise ToolError("Route checks need the Wholesale section.")
    acc = Account.objects.filter(pk=supplier_id).first()
    if not acc:
        raise ToolError("No such account. Use find_accounts for the id.")
    if not destination_ok(str(number or "")):  # never guess: normalise() would drop the letters (#398)
        raise ToolError("That number has letters or other characters in it. Ask for the number again, "
                        "digits only with the country code.")
    dest = normalise(str(number or ""))
    checks = []

    def step(name, ok, detail):
        checks.append({"check": name, "ok": ok, "detail": detail})

    out = {"supplier": acc.title, "supplier_id": acc.pk, "number": dest, "sender": sender or None,
           "checks": checks, "page": "/wholesale/routes/",
           "note": "A dry run of the live logic: nothing was saved or sent. Bind state, rates and caps are as of now."}

    # 1. Which stream (sms/streams.py): our numbers first, on every kind of login.
    logins = list(SmppUser.objects.filter(account=acc).values_list("role", flat=True))
    outbound_login = SmppUser.WHOLESALE in logins
    if is_ours(acc.tenant_id, dest):
        step("Is the number ours?", True, "Yes: it's in one of our billing groups, so it takes the Our numbers stream.")
        from .tools import number_info
        info = number_info(ctx, dest)
        out.update(stream="Our numbers", outcome="Accepted and passed to the Client the number is allocated to",
                   number_info=info)
        return _plain(out)
    step("Is the number ours?", False, "No: it isn't in any of our billing groups.")
    send_back = refusals.code_for(acc, "smpp")
    if not (acc.sms_onward or outbound_login):
        step("Does this Supplier carry on to other numbers?", False,
             "No: 'Carry their SMS to numbers that aren't ours' is off and they have no outbound login.")
        out.update(stream="Sent back", outcome="Sent back with the Supplier's send-back code, not billed",
                   answer=_label(send_back))
        return _plain(out)
    step("Does this Supplier carry on to other numbers?", True,
         "Yes: " + ("carry-on is on for their numbers login" if acc.sms_onward else "they have an outbound login")
         + ". The outbound router decides.")
    # On a numbers login (sms_onward) a router refusal for want of a price or route becomes the send-back code.
    route_refusal_becomes_send_back = acc.sms_onward and not outbound_login

    def refused(code, why, route=False):
        if route and route_refusal_becomes_send_back:
            out.update(stream="Sent back", outcome=f"Sent back ({why})", answer=_label(send_back))
        else:
            out.update(stream="Refused by the router", outcome=f"Refused: {why}",
                       answer=_label(engine.smpp_key(code)))
        return _plain(out)

    # 2. The router's checks, in engine._accept's order.
    customer = Customer.objects.filter(account=acc).first()
    if not customer or not customer.enabled or not acc.active:
        step("Outbound traffic enabled?", False, "Wholesale traffic isn't enabled for this account.")
        return refused(engine.RSUBMITFAIL, "wholesale traffic is not enabled for this account", route=True)
    step("Outbound traffic enabled?", True, "Yes.")
    if not destination_ok(str(number or "")) or not dest.isdigit() or not 7 <= len(dest) <= 15:
        step("Valid international number?", False, "No: it must be 7 to 15 digits with the country code.")
        return refused(engine.RINVDSTADR, "not a valid international number", route=True)
    step("Valid international number?", True, "Yes.")
    if sender:
        if len(sender) > 20 or not customer.sender_allowed(sender):
            step("Sender ID allowed?", False, f"No: {sender} is too long or not on their allowed list.")
            return refused(engine.RINVSRCADR, f"sender ID {sender} not allowed")
        step("Sender ID allowed?", True, "Yes." if customer.allowed_senders else "Yes (no allowed list is set).")
    now = timezone.now()
    for limit, month in ((customer.daily_limit, False), (customer.monthly_limit, True)):
        if limit:
            used = engine.usage(acc, now, month=month)[0]
            ok = used < limit
            step(f"{'Monthly' if month else 'Daily'} message cap", ok, f"{used} of {limit} used.")
            if not ok:
                return refused(engine.RTHROTTLED, f"{'monthly' if month else 'daily'} cap of {limit} reached")
    rule = engine.check_rules(acc, sender or "", dest, "", now)
    if rule:
        step("Blocking rules", False, f"Blocked by rule: {rule} (the real message's text may match others too).")
        return refused(engine.RSUBMITFAIL, f"blocked by rule {rule}")
    step("Blocking rules", True, "No rule matches this sender and number (rules on the text can't be checked "
                                 "without a message).")
    country, network = engine.lookup(dest)
    if not country:
        step("Country found?", False, "No country matches this number.")
        return refused(engine.RINVDSTADR, "unknown country for this number", route=True)
    step("Country found?", True, f"{country}" + (f", {network}" if network else " (network not known from the prefix)"))
    out.update(country=str(country), network=str(network) if network else None)
    if customer.blocked_countries.filter(pk=country.pk).exists():
        step("Destination allowed for this Supplier?", False, f"{country} is blocked for them.")
        return refused(engine.RINVDSTADR, f"{country} is a blocked destination for this Supplier", route=True)
    sell = engine.rate_for(SellRate, acc, country, network)
    if sell is None:
        step("Money in rate?", False, f"They have no rate for {network or country}.")
        return refused(engine.RINVDSTADR, f"no rate for {network or country}", route=True)
    step("Money in rate?", True, f"{sell} per message ({customer.get_charge_on_display().lower()}).")
    out["money_in_per_message"] = sell

    ranked = engine.candidates(customer, country, network, sell)
    up = set(VendorBind.objects.filter(enabled=True, bound=True).values_list("account_id", flat=True))
    names = dict(Account.objects.filter(pk__in=[c.vendor_id for c in ranked]).values_list("pk", "title"))
    clients = [{"order": i + 1, "client": names.get(c.vendor_id), "client_id": c.vendor_id,
                "money_out_per_message": c.buy_rate, "margin_per_message": sell - c.buy_rate,
                "delivered_pct_24h": c.delivery, "share_pct": c.share, "bind_up": c.vendor_id in up}
               for i, c in enumerate(ranked)]
    if ctx.money:
        out["clients_in_order"] = clients
    else:
        out["clients_in_order"] = [{k: v for k, v in r.items() if k not in ("money_out_per_message",
                                                                          "margin_per_message")} for r in clients]
        out.pop("money_in_per_message", None)
    if not ranked:
        why = [] if customer.route_plan_id else ["no route plan, so every Client with a rate and a bind counts"]
        with_rate = BuyRate.objects.filter(country=country).values_list("account_id", flat=True).distinct().count()
        why.append(f"{with_rate} Client(s) have a Money out rate for {country}")
        if not customer.allow_loss:
            why.append("routing below cost is off")
        step("A Client can carry it?", False, "No: " + "; ".join(why) + ".")
        return refused(engine.RSUBMITFAIL, f"no route to {network or country}", route=True)
    mode = customer.route_plan.get_mode_display() if customer.route_plan_id else "Least cost"
    step("A Client can carry it?", True, f"{len(ranked)} Client(s), tried in this order ({mode}).")
    if customer.available is not None and customer.available < sell:
        step("Credit", False, f"Only {customer.available} available.")
        return refused(engine.RX_NO_CREDIT, "not enough credit")
    if customer.available is not None:
        step("Credit", True, f"{customer.available} available.")
    first_up = next((r for r in clients if r["bind_up"]), None)
    if first_up is None:
        out.update(stream="Wholesale (carried on)",
                   outcome="Accepted, but every Client in the order has its bind down: it would wait in the queue "
                           "and fail or expire if none comes back",
                   answer=_label("smpp:0x00"))
    else:
        skipped = [r["client"] for r in clients[:clients.index(first_up)]]
        out.update(stream="Wholesale (carried on)",
                   outcome=f"Accepted and sent to {first_up['client']}"
                           + (f" ({', '.join(skipped)} skipped: bind down)" if skipped else ""),
                   answer=_label("smpp:0x00"))
    if mode.lower().startswith("split"):
        out["note"] += " Split routes pick the first Client at random by share, so the order varies per message."
    return _plain(out)


DESCRIPTION = (
    "Dry run of one SMS from a Supplier to a number, through the live logic, saving and sending nothing: which "
    "stream it takes (our numbers, carried on, sent back), every router check in order (enabled, valid number, "
    "sender, caps, blocking rules, country, blocked destinations, Money in rate, route plan, credit), the Clients "
    "it would try in order with Money out, margin, delivered % and whether their bind is up, and the exact code "
    "the Supplier would get. Use it for 'where would this go?', 'why is X being refused?', 'will Kenya work for "
    "Ardent?', and before and after suggesting a routing change.")
