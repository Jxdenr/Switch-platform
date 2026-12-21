"""Per-login drop thresholds (monitor.DropWatch): which percent applies to a given Supplier/Client and country."""


def for_user(user):
    """{(account_id, country_id): percent} for this login, or {} (also for anonymous/None)."""
    if not getattr(user, "pk", None):
        return {}
    from .models import DropWatch
    return {(w.account_id, w.country_id): w.percent for w in DropWatch.objects.filter(user=user)}


def percent_for(rules, default, accounts=(), country=None):
    """Most specific rule wins: account+country, then account, then country, then the login's own
    'all traffic' rule, then the portal default. With several accounts (Supplier and Client of one
    route), the lowest matching percent wins: the boss asked to hear about either."""
    if not rules:
        return default
    for keys in ([(a, country) for a in accounts if a and country],
                 [(a, None) for a in accounts if a],
                 [(None, country)] if country else [],
                 [(None, None)]):
        found = [rules[k] for k in keys if k in rules]
        if found:
            return min(found)
    return default


# ---- AI tools: the asker's own thresholds. These write, but only the asker's own alert preference
# (like their Telegram briefing time), never routing, prices or anything another login sees.

def my_drop_alerts(ctx):
    from core.tenancy import current_id
    from monitor.models import AlertSettings, DropWatch
    from core.models import Tenant
    tenant = Tenant.objects.filter(pk=current_id()).first()
    cfg = AlertSettings.for_tenant(tenant) if tenant else AlertSettings()
    return {"portal_default_percent": cfg.drop_percent,
            "mine": [{"id": w.pk, "percent": w.percent, "scope": w.scope(), "account_id": w.account_id,
                      "country": w.country.name if w.country_id else None}
                     for w in DropWatch.objects.filter(user=ctx.user).select_related("account", "country")]}


def set_my_drop_alert(ctx, percent=None, account_id=None, country=None, remove=False):
    from assistant.tools import ToolError, _by_dial_code
    from core.models import Country
    from crm.models import Account
    from monitor.models import DropWatch
    acc = cty = None
    if account_id:
        acc = Account.objects.filter(pk=account_id).first()
        if acc is None:
            raise ToolError("No such account in this portal (use find_accounts).")
    if country:
        cty = (Country.objects.filter(name__iexact=country).first()
               or Country.objects.filter(iso2__iexact=country).first() or _by_dial_code(country.lstrip("+")))
        if cty is None:
            raise ToolError(f"Unknown country: {country}")
    scope = {"user": ctx.user, "account": acc, "country": cty}
    if remove:
        n = DropWatch.objects.filter(**scope).delete()[0]
        return {"removed": bool(n), "now": my_drop_alerts(ctx)}
    try:
        percent = int(percent)
    except (TypeError, ValueError):
        raise ToolError("Give a percent from 1 to 90.")
    if not 1 <= percent <= 90:
        raise ToolError("Give a percent from 1 to 90.")
    DropWatch.objects.update_or_create(**scope, defaults={"percent": percent})
    return {"saved": True, "now": my_drop_alerts(ctx),
            "note": "Applies to this login only. Traffic answers (traffic_changes) use every kind of threshold. "
                    "Needs attention and the morning briefing compare whole Suppliers and Clients, so there only "
                    "'all traffic' and one-account thresholds count; a country threshold is used when they ask "
                    "about traffic. Say this if you saved a country one. Small routes are still 'too small to "
                    "judge'."}
