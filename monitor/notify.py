"""Send alerts by email, Telegram and webhook. One message per audience per check, however many binds changed,
so a carrier outage that drops 20 binds sends one email, not 20.

Costs nothing to run: email goes through the SMTP account in .env (EMAIL_HOST...), webhooks are a
plain https POST. Without EMAIL_HOST, emails are printed to the log instead (nothing is sent).
"""
import ipaddress
import logging
import socket
from urllib.parse import urlparse

import requests
from django.conf import settings
from django.contrib.auth import get_user_model

from .models import AlertEvent, AlertSettings

logger = logging.getLogger(__name__)
WEBHOOK_TIMEOUT = 5
ICONS = {"down": "🔴", "up": "🟢", "flapping": "🟠", "steady": "🔵", "test": "⚪", "traffic": "🟡"}


def email_ready():
    """True when an SMTP account is set up, so emails really go out (not just to the log)."""
    return bool(settings.EMAIL_HOST)


def webhook_problem(url):
    """Why we won't post to this address, or None. Only public https addresses: never our own
    server or private networks (that would let a portal reach our internal services)."""
    try:
        u = urlparse(url)
    except ValueError:
        return "That isn't a web address."
    if u.scheme != "https" or not u.hostname:
        return "Use an https:// address."
    try:
        infos = socket.getaddrinfo(u.hostname, u.port or 443, proto=socket.IPPROTO_TCP)
    except (socket.gaierror, UnicodeError):
        return "We can't find that address. Check it's spelled right."
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if not ip.is_global:
            return "That address points to a private or internal network. Use a public https address."
    return None


def owner_emails(tenant):
    from core.models import Profile
    return sorted({p.user.email for p in Profile.objects.filter(tenant=tenant, role=Profile.ROLE_OWNER,
                                                                user__is_active=True).select_related("user")
                   if p.user.email})


def admin_emails():
    User = get_user_model()
    return sorted({e for e in User.objects.filter(is_superuser=True, is_active=True).values_list("email", flat=True) if e})


def line(e, with_portal=False):
    portal = f"[{e.tenant.name}] " if with_portal and e.tenant_id else ""
    return f"{ICONS.get(e.kind, '')} {e.get_kind_display().upper()}: {portal}{e.label}. {e.detail}".strip()


def subject(events, with_portal=False):
    if len(events) == 1:
        e = events[0]
        portal = f"[{e.tenant.name}] " if with_portal and e.tenant_id else ""
        return f"{e.get_kind_display()}: {portal}{e.label}"[:180]
    counts = {}
    for e in events:
        counts[e.get_kind_display().lower()] = counts.get(e.get_kind_display().lower(), 0) + 1
    return f"{len(events)} connection alerts: " + ", ".join(f"{n} {k}" for k, n in counts.items())


def body(events, with_portal=False, page="/binds/"):
    site = getattr(settings, "SITE_URL", "").rstrip("/")
    out = [line(e, with_portal) for e in events]
    out += ["", f"Connection history and live status: {site}{page}" if site else "See Bind status in the portal.",
            "Change who gets these alerts on the portal's Alerts page."]
    return "\n".join(out)


def deliver(cfg, events, with_portal=False, emails=(), page="/binds/"):
    """Send one email and one webhook post for `events` under one settings row. Returns (sent_to, errors)."""
    sent, errors = [], []
    if not cfg.send_recovered:
        events = [e for e in events if e.kind != AlertEvent.UP]
    if not cfg.enabled or not events:
        return sent, errors
    to = sorted(set(emails) | set(cfg.addresses()))
    if to:
        from emails import sender
        from emails.models import EmailLog
        result = sender.send(EmailLog.ALERT, subject(events, with_portal), to, body(events, with_portal, page),
                             from_email=settings.ALERT_FROM_EMAIL, tenant=events[0].tenant if not with_portal else None)
        if result.ok:
            sent += to
        else:
            errors.append(f"Email not sent: {result.error}"[:150])
    if cfg.telegram_bot_token and cfg.telegram_chat_id:
        text = "\n".join(line(e, with_portal) for e in events)
        ok, err = telegram(cfg.telegram_bot_token, cfg.telegram_chat_id, text)
        if ok:
            sent.append("Telegram")
        else:
            errors.append(f"Telegram not sent: {err}"[:150])
    if cfg.webhook_url:
        problem = webhook_problem(cfg.webhook_url)
        if problem:
            errors.append(f"Webhook not sent: {problem}")
        else:
            text = "\n".join(line(e, with_portal) for e in events)
            payload = {"text": text, "content": text[:1900],
                       "alerts": [{"type": e.kind, "connection": e.label, "detail": e.detail,
                                   "portal": e.tenant.name if with_portal and e.tenant_id else None,
                                   "at": e.at.isoformat()} for e in events]}
            try:
                r = requests.post(cfg.webhook_url, json=payload, timeout=WEBHOOK_TIMEOUT, allow_redirects=False)
                if r.status_code >= 300:
                    errors.append(f"Webhook answered {r.status_code}.")
                else:
                    sent.append("webhook")
            except requests.RequestException as ex:
                errors.append(f"Webhook failed: {type(ex).__name__}"[:150])
    return sent, errors


TELEGRAM_API = "https://api.telegram.org"


def telegram(token, chat_id, text):
    """Post one message to a Telegram chat through the portal's own bot. (ok, error in words)."""
    from core.environment import blocked_reason, outbound_allowed
    url = f"{TELEGRAM_API}/bot{token}/sendMessage"
    if not outbound_allowed(url):
        return False, blocked_reason(url)
    try:
        r = requests.post(url, json={"chat_id": chat_id, "text": text[:4000], "disable_web_page_preview": True},
                          timeout=WEBHOOK_TIMEOUT, allow_redirects=False)
    except requests.RequestException as ex:
        return False, f"couldn't reach Telegram ({type(ex).__name__})"
    if r.status_code == 200:
        return True, ""
    try:
        why = r.json().get("description", "")
    except ValueError:
        why = ""
    if r.status_code == 401:
        return False, "Telegram says the bot token is wrong."
    if r.status_code in (400, 403):
        return False, f"Telegram refused it: {why or r.status_code}. Check the chat ID and that the bot is in the chat."
    return False, f"Telegram answered {r.status_code} {why}".strip()


def dispatch(events):
    """Send freshly created AlertEvents to each portal's people and to the platform admin."""
    by_tenant = {}
    for e in events:
        if e.tenant_id:
            by_tenant.setdefault(e.tenant_id, []).append(e)
    results = {e.pk: ([], []) for e in events}
    for tenant_id, evs in by_tenant.items():
        cfg = AlertSettings.for_tenant(evs[0].tenant)
        sent, errs = deliver(cfg, evs, emails=owner_emails(evs[0].tenant) if cfg.email_owners else ())
        for e in evs:
            results[e.pk][0].extend(sent)
            results[e.pk][1].extend(errs)
    pcfg = AlertSettings.for_platform()
    pevents = [e for e in events if not e.tenant_id or pcfg.all_portals]
    if pevents:
        sent, errs = deliver(pcfg, pevents, with_portal=True,
                             emails=admin_emails() if pcfg.email_owners else (), page="/platform/alerts/")
        for e in pevents:
            results[e.pk][0].extend(f"platform: {s}" for s in sent)
            results[e.pk][1].extend(f"platform: {x}" for x in errs)
    for e in events:
        sent, errs = results[e.pk]
        e.sent_to = ", ".join(dict.fromkeys(sent))[:600] or ("" if errs else "Not sent: alerts are off or no address is set")
        e.error = " ".join(errs)[:300]
        e.save(update_fields=["sent_to", "error"])


def send_test(tenant):
    """A test alert for one portal (or the platform admin when tenant is None) only."""
    cfg = AlertSettings.for_tenant(tenant)
    e = AlertEvent.objects.create(tenant=tenant, kind=AlertEvent.TEST, label="Test alert",
                                  detail="If you can read this, alerts reach you. Nothing is wrong.")
    if not cfg.enabled:
        e.error = "Alerts are switched off, so nothing was sent."
    else:
        if tenant is None:
            emails = admin_emails() if cfg.email_owners else ()
        else:
            emails = owner_emails(tenant) if cfg.email_owners else ()
        sent, errs = deliver(cfg, [e], with_portal=False, emails=emails,
                             page="/platform/alerts/" if tenant is None else "/binds/")
        e.sent_to = ", ".join(sent)[:600]
        e.error = (" ".join(errs) or ("" if sent else "Nobody to send to: add an email address, Telegram chat or webhook."))[:300]
    e.save(update_fields=["sent_to", "error"])
    return e
