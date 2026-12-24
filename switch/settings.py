"""Django settings. Configure with environment variables (see .env.example)."""
import os
import sys
import re
from pathlib import Path

import dj_database_url

BASE_DIR = Path(__file__).resolve().parent.parent

SECRET_KEY = os.environ.get("SECRET_KEY", "dev-only-insecure-key")
DEBUG = os.environ.get("DEBUG", "1") == "1"
if not DEBUG and (SECRET_KEY == "dev-only-insecure-key" or len(SECRET_KEY) < 40):
    from django.core.exceptions import ImproperlyConfigured
    raise ImproperlyConfigured("Set SECRET_KEY to a long random value in .env before running with DEBUG=0.")
# Which copy this is: production (live), staging (test server) or local. See core/environment.py.
APP_ENV = os.environ.get("APP_ENV", "local" if DEBUG else "production").strip().lower()
if APP_ENV not in ("production", "staging", "local"):
    from django.core.exceptions import ImproperlyConfigured
    raise ImproperlyConfigured("APP_ENV must be production, staging or local.")
if APP_ENV == "production" and DEBUG:
    from django.core.exceptions import ImproperlyConfigured
    raise ImproperlyConfigured("The live copy (APP_ENV=production) must run with DEBUG=0.")
# Test and local copies only connect out to these hosts (plus this machine and private addresses).
# Comma separated; `.example.com` allows a domain and its subdomains. Ignored on the live copy.
OUTBOUND_ALLOW_HOSTS = [h.strip() for h in os.environ.get("OUTBOUND_ALLOW_HOSTS", "").split(",") if h.strip()]
# This switch's own public SIP addresses (live: 15.235.120.18). Never accepted as a Client termination
# address, IVR SIP target or Supplier origination IP, so calls can't loop back into us (#355).
# Blank = VOICE_PUBLIC_IP (FreeSWITCH's external address) when that is set (#370); manage.py check warns on
# live when both are blank.
VOICE_OWN_IPS = [h.strip() for h in (os.environ.get("VOICE_OWN_IPS") or os.environ.get("VOICE_PUBLIC_IP") or "")
                 .split(",") if h.strip()]
# Test and local copies send every email here instead (blank: emails are printed to the log, not sent).
# Our switch's public address and SMPP port, shown to people (e.g. the route strip on connection forms).
# (Not SMPP_PUBLIC_PORT: docker-compose uses that name for its host:port binding, e.g. 127.0.0.1:2776 on test.)
SHOWN_SERVER_IP = os.environ.get("SHOWN_SERVER_IP", "15.235.120.18").strip()
SHOWN_SMPP_PORT = 2775
EMAIL_REDIRECT_TO = os.environ.get("EMAIL_REDIRECT_TO", "").strip()

ALLOWED_HOSTS = os.environ.get("ALLOWED_HOSTS", "localhost,127.0.0.1").split(",")
# The voice switch runs on the server itself and asks the app at http://127.0.0.1:<WEB_PORT>.
# The web port is only published on 127.0.0.1, so this name can't arrive from outside.
# switchapp.internal: the web container's name on the private docker network, used by Jasmin (see
# sms/management/commands/sync_jasmin.py). Nothing outside the server can reach it under that name.
for _h in ("127.0.0.1", "localhost", "switchapp.internal"):
    if _h not in ALLOWED_HOSTS:
        ALLOWED_HOSTS.append(_h)
CSRF_TRUSTED_ORIGINS = [o for o in os.environ.get("CSRF_TRUSTED_ORIGINS", "").split(",") if o]

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.humanize",
    "core",
    "crm",
    "inventory",
    "sms",
    "voice",
    "wholesale",
    "captures",
    "routetests",
    "emails",
    "monitor",
    "assistant",
    "imports",
    "reconcile",
    "connector",
    "womble",
    "workplace",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    # Every page needs a login unless the view is marked @login_not_required.
    "django.contrib.auth.middleware.LoginRequiredMiddleware",
    "core.middleware.SearchQueryMiddleware",
    "core.middleware.TenantMiddleware",
    "core.middleware.TwoFactorSetupMiddleware",
    "core.middleware.TermsMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "switch.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "core.context.ui",
                "core.context.environment",
                "core.context.nav",
            ],
        },
    },
]

WSGI_APPLICATION = "switch.wsgi.application"

DATABASES = {
    "default": dj_database_url.config(
        default=f"sqlite:///{BASE_DIR / 'db.sqlite3'}", conn_max_age=600, conn_health_checks=True
    )
}

# Argon2 for new and changed passwords; older PBKDF2 hashes still work and are upgraded on sign-in.
PASSWORD_HASHERS = [
    "django.contrib.auth.hashers.Argon2PasswordHasher",
    "django.contrib.auth.hashers.PBKDF2PasswordHasher",
]
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator", "OPTIONS": {"min_length": 12}},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "en-gb"
TIME_ZONE = os.environ.get("TIME_ZONE", "UTC")
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
STATICFILES_DIRS = [BASE_DIR / "static"]
STATIC_ROOT = BASE_DIR / "staticfiles"

# Keep Django's field count and in-memory upload thresholds explicit.
# Larger files spool to disk. Import and number CSV readers enforce the 15 MB limit.
DATA_UPLOAD_MAX_NUMBER_FIELDS = 1000
FILE_UPLOAD_MAX_MEMORY_SIZE = 2621440

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
LOGIN_URL = "login"
LOGIN_REDIRECT_URL = "dashboard"
LOGOUT_REDIRECT_URL = "login"

# Sessions: signed out after 12 hours, cookies only over HTTPS when DEBUG is off.
SESSION_COOKIE_AGE = int(os.environ.get("SESSION_HOURS", "12")) * 3600
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
PASSWORD_RESET_TIMEOUT = 3 * 86400  # invite and reset links last 3 days
# Roles that must use an authenticator code, besides platform admins (always). E.g. "owner".
REQUIRE_2FA_ROLES = [r for r in os.environ.get("REQUIRE_2FA_ROLES", "").split(",") if r]
# Behind our own TLS proxy (Caddy): trust its X-Forwarded-Proto and last X-Forwarded-For entry.
TRUST_PROXY = os.environ.get("TRUST_PROXY", "0" if DEBUG else "1") == "1"
if TRUST_PROXY:
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
if not DEBUG:
    SESSION_COOKIE_SECURE = CSRF_COOKIE_SECURE = True
    SECURE_SSL_REDIRECT = os.environ.get("SECURE_SSL_REDIRECT", "1") == "1"
    SECURE_REDIRECT_EXEMPT = [r"^health/", r"^ingest/", r"^api/"]  # machine endpoints
    SECURE_HSTS_SECONDS = int(os.environ.get("HSTS_SECONDS", "31536000"))
    SECURE_CONTENT_TYPE_NOSNIFF = True
    SECURE_REFERRER_POLICY = "same-origin"
X_FRAME_OPTIONS = "DENY"
# Django's built-in database admin reaches every portal's data. Off unless DJANGO_ADMIN=1.
DJANGO_ADMIN_ENABLED = os.environ.get("DJANGO_ADMIN", "1" if DEBUG else "0") == "1"

# Inbound SMS from Jasmin is posted to /ingest/jasmin/ with this shared secret.
INGEST_TOKEN = os.environ.get("INGEST_TOKEN", "dev-ingest-token")
# During a rotation only: the old token, still accepted by the receivers until senders have the new one.
INGEST_TOKEN_PREVIOUS = os.environ.get("INGEST_TOKEN_PREVIOUS", "")
if not DEBUG and (INGEST_TOKEN == "dev-ingest-token" or INGEST_TOKEN.startswith("CHANGE") or len(INGEST_TOKEN) < 24):
    from django.core.exceptions import ImproperlyConfigured
    raise ImproperlyConfigured("Set INGEST_TOKEN to a long random value in .env before running with DEBUG=0.")
# Jasmin management (jCli) used by `manage.py sync_jasmin`.
JASMIN_JCLI_HOST = os.environ.get("JASMIN_JCLI_HOST", "jasmin")
JASMIN_JCLI_PORT = int(os.environ.get("JASMIN_JCLI_PORT", "8990"))
JASMIN_JCLI_USER = os.environ.get("JASMIN_JCLI_USER", "jcliadmin")
JASMIN_JCLI_PASSWORD = os.environ.get("JASMIN_JCLI_PASSWORD", "jclipwd")
# URL Jasmin calls for every inbound message (our ingest endpoint, reachable from the Jasmin container).
JASMIN_MO_CALLBACK_URL = os.environ.get("JASMIN_MO_CALLBACK_URL", "") or "http://switchapp.internal:8000/ingest/jasmin/"
# Jasmin refuses an HTTP connector URL whose host has no dot ("HttpConnector url syntax is invalid"), so the
# old setting http://web:8000/... never worked. Servers whose .env still says "web" get the alias instead.
JASMIN_MO_CALLBACK_URL = re.sub(r"^(https?://)web(?=[:/])", r"\1switchapp.internal", JASMIN_MO_CALLBACK_URL)
FORWARD_MAX_ATTEMPTS = int(os.environ.get("FORWARD_MAX_ATTEMPTS", "5"))
# SMS for our numbers that no Client took in this many hours are given up (EXPIRED receipt). 0 = never.
SMS_DELIVERY_TIMEOUT_HOURS = int(os.environ.get("SMS_DELIVERY_TIMEOUT_HOURS", "24"))
FORWARD_TIMEOUT = float(os.environ.get("FORWARD_TIMEOUT", "10"))
# Seconds one partner may use of one HTTP sending pass before its other items wait for the next pass (#365).
FORWARD_PASS_BUDGET = float(os.environ.get("FORWARD_PASS_BUDGET") or "10")
# How many partners the HTTP sender serves at once; one request at a time per partner (#372).
FORWARD_WORKERS = int(os.environ.get("FORWARD_WORKERS") or "4")

# Statements and invoices. COMPANY_DETAILS appears on every document: address, VAT/company
# number and the bank details suppliers should pay into (use \n for new lines in .env).
COMPANY_NAME = os.environ.get("COMPANY_NAME", "Your Company Ltd")
DEFAULT_CURRENCY = os.environ.get("DEFAULT_CURRENCY", "GBP")
COMPANY_DETAILS = os.environ.get("COMPANY_DETAILS", "").replace("\\n", "\n")
STATEMENT_SEND_DAY = int(os.environ.get("STATEMENT_SEND_DAY", "1"))

# Email: invoices, statements, login invites, password resets and alerts all go through
# emails.sender. Pick a provider with EMAIL_PROVIDER; nothing else in the code names one.
#   postmark / resend: set EMAIL_API_KEY (the provider's SMTP token or API key) and we fill in the rest.
#   smtp: any other service (Brevo, Amazon SES, Mailgun, Gmail...): set EMAIL_HOST, _PORT, _HOST_USER, _HOST_PASSWORD.
#   off: nothing is sent; emails are printed to the log and shown as "not sent" in the master admin.
# Left empty, it is "smtp" when EMAIL_HOST is set (older .env files) and "off" otherwise.
EMAIL_PRESETS = {
    "postmark": {"host": "smtp.postmarkapp.com", "port": 587, "user": None},  # user = the server token
    "resend": {"host": "smtp.resend.com", "port": 587, "user": "resend"},
}
EMAIL_PROVIDER = (os.environ.get("EMAIL_PROVIDER", "").strip().lower()
                  or ("smtp" if os.environ.get("EMAIL_HOST") else "off"))
EMAIL_API_KEY = os.environ.get("EMAIL_API_KEY", "")
_preset = EMAIL_PRESETS.get(EMAIL_PROVIDER, {})
EMAIL_HOST = os.environ.get("EMAIL_HOST") or _preset.get("host", "")
EMAIL_PORT = int(os.environ.get("EMAIL_PORT") or _preset.get("port", 587))
EMAIL_HOST_USER = os.environ.get("EMAIL_HOST_USER") or (
    (_preset["user"] or EMAIL_API_KEY) if _preset else "")
EMAIL_HOST_PASSWORD = os.environ.get("EMAIL_HOST_PASSWORD") or (EMAIL_API_KEY if _preset else "")
EMAIL_USE_SSL = os.environ.get("EMAIL_USE_SSL", "0") == "1"  # port 465 only; leave 0 with 587
EMAIL_USE_TLS = not EMAIL_USE_SSL and os.environ.get("EMAIL_USE_TLS", "1") == "1"
EMAIL_TIMEOUT = int(os.environ.get("EMAIL_TIMEOUT", "15"))  # seconds; a stuck mail server can't hang a page
# Live copy: sent as addressed. Test and local copies: every email goes to EMAIL_REDIRECT_TO only
# (or, when that's blank, is printed to the log and counts as "email off"), so no real customer
# gets a test invoice. See core/environment.py.
_email_on = EMAIL_PROVIDER != "off" and bool(EMAIL_HOST)
EMAIL_BACKEND = ("django.core.mail.backends.smtp.EmailBackend" if _email_on and APP_ENV == "production"
                 else "core.mail.RedirectEmailBackend" if _email_on and EMAIL_REDIRECT_TO
                 else "django.core.mail.backends.console.EmailBackend")
DEFAULT_FROM_EMAIL = os.environ.get("DEFAULT_FROM_EMAIL", "billing@example.com")
# Bind-down alerts (monitor app). Sent from this address through the same email provider.
ALERT_FROM_EMAIL = os.environ.get("ALERT_FROM_EMAIL", DEFAULT_FROM_EMAIL)
# The portal's public address, used for links in alert emails, e.g. https://switch.example.com
SITE_URL = os.environ.get("SITE_URL", "")
# The company named in the Terms and Conditions (/terms/).
TERMS_COMPANY = os.environ.get(
    "TERMS_COMPANY", "Konekta Tel Ltd (company number 16538796, 26 Moorland Drive, Pudsey LS28 8ER)")

# Built-in SMPP server: suppliers bind to send us SMS, clients bind to receive theirs.
SMPP_SERVER_HOST = os.environ.get("SMPP_SERVER_HOST", "0.0.0.0")
SMPP_SERVER_PORT = int(os.environ.get("SMPP_SERVER_PORT", "2775"))
# SMPP server processes sharing port 2775. One process tops out at about 28 messages a second end to end
# (load test, 15 Dec 2026), because it does its database work one step at a time; each extra process adds
# about as much again, until the database or the router is the limit. 1 = the old single process.
SMPP_WORKERS = max(1, int(os.environ.get("SMPP_WORKERS", "4")))
# Outbound SMS routing reads each vendor's delivery rate over the last 24 hours. Recounted at most this
# often per process (seconds); 0 = recount for every message (slow at volume).
ROUTING_STATS_SECONDS = int(os.environ.get("ROUTING_STATS_SECONDS", "60"))
# Port 2775 answers only addresses written on an SMPP login in some portal (a firewall kept up to date
# by the portals). Off until every live login has its IPs filled in: check with `manage.py smpp_ip_check`.
# Most connections one SMPP login may hold on one SMPP process (several processes: SMPP_WORKERS).
SMPP_MAX_SESSIONS = int(os.environ.get("SMPP_MAX_SESSIONS", "20"))
SMPP_ONLY_KNOWN_IPS = os.environ.get("SMPP_ONLY_KNOWN_IPS", "0") == "1"
SMPP_ALWAYS_ALLOW = [x for x in os.environ.get("SMPP_ALWAYS_ALLOW", "").replace(",", " ").split() if x]

# Wholesale SMS (customers send us traffic, we route it to vendors). All wholesale rates and
# balances are in this one currency.
# Outbound SMS uses each portal's own default currency (Settings); this is only the fallback.
WHOLESALE_CURRENCY = os.environ.get("WHOLESALE_CURRENCY", DEFAULT_CURRENCY)
# A message with a vendor and no receipt after this long is marked UNKNOWN ("no receipt from route").
WHOLESALE_DLR_TIMEOUT_HOURS = int(os.environ.get("WHOLESALE_DLR_TIMEOUT_HOURS", "72"))
# A queued message no vendor could take within this many seconds is rejected (and refunded).
WHOLESALE_QUEUE_TIMEOUT = int(os.environ.get("WHOLESALE_QUEUE_TIMEOUT", "600"))
WHOLESALE_MAX_VENDOR_ATTEMPTS = int(os.environ.get("WHOLESALE_MAX_VENDOR_ATTEMPTS", "4"))
# When the first-choice vendor is up but at its speed limit (TPS) or window, a message waits this many
# seconds for it before moving to the next vendor in the plan (which usually costs more). 0 = move at once.
WHOLESALE_BUSY_WAIT_SECONDS = int(os.environ.get("WHOLESALE_BUSY_WAIT_SECONDS", "5"))
# The outbound router keeps every SMPP link in one process but does its database work (route choice, answers,
# receipts) in this many processes side by side, so it can use more than one CPU core. 0 = all in one process.
# Logins, customers, rates, rules and routes read for every message are kept this many seconds per process
# (core/hotcache.py), so an edit reaches traffic within this time. 0 = read every time (tests do).
HOT_CACHE_SECONDS = 0 if sys.argv[1:2] == ["test"] else int(os.environ.get("HOT_CACHE_SECONDS", "5"))
WHOLESALE_ROUTER_DB_PROCESSES = int(os.environ.get("WHOLESALE_ROUTER_DB_PROCESSES", "4"))
WHOLESALE_DLR_MAX_ATTEMPTS = int(os.environ.get("WHOLESALE_DLR_MAX_ATTEMPTS", "8"))
# A handset's reply goes to the customer whose message it got within this many days.
WHOLESALE_REPLY_DAYS = int(os.environ.get("WHOLESALE_REPLY_DAYS", "7"))
# Message text is personal data: wholesale message text is cleared after this many days (metadata stays).
WHOLESALE_BODY_RETENTION_DAYS = int(os.environ.get("WHOLESALE_BODY_RETENTION_DAYS", "30"))

# Bind captures (PCAP). The web app and the capture agent share this folder (docker volume).
CAPTURE_DIR = os.environ.get("CAPTURE_DIR", str(BASE_DIR / "var" / "captures"))
CAPTURE_KEEP_HOURS = int(os.environ.get("CAPTURE_KEEP_HOURS", "24"))
# Test calls ("Place test call"): the web app and the voice switch share this folder (docker volume).
CALLTEST_DIR = os.environ.get("CALLTEST_DIR", str(BASE_DIR / "var" / "calltests"))
# Phone menu (IVR) greetings and voicemails: the web app and the voice switch share this folder (docker
# volume), mounted at the same path in both, so a file's path means the same thing to each.
VOICE_MEDIA_DIR = os.environ.get("VOICE_MEDIA_DIR", str(BASE_DIR / "var" / "voicemedia"))
VOICE_UPLOAD_MAX_MB = int(os.environ.get("VOICE_UPLOAD_MAX_MB", "10"))
# Errors (a page crashing, a background service failing) are also saved for the platform admin's
# Errors page (core.errorlog). Console output is unchanged.
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {"platform_errors": {"class": "core.errorlog.DbErrorHandler", "level": "ERROR"}},
    "loggers": {name: {"handlers": ["platform_errors"]}
                for name in ("django.request", "smpp", "sms", "wholesale", "crm", "core")},
}


# AI help (assistant/). Needs an Anthropic API key; without one the Ask for help button explains
# that AI help isn't set up on this server. Each portal also has to be switched on by the platform
# admin (Platform > Portals > portal > AI help).
ANTHROPIC_API_KEY = os.environ.get("ANTHROPIC_API_KEY", "").strip()
ASSISTANT_EFFORT = os.environ.get("ASSISTANT_EFFORT", "medium").strip()
ASSISTANT_MAX_MESSAGES = int(os.environ.get("ASSISTANT_MAX_MESSAGES", "30"))  # per chat, from the person
# The name the chat box shows for the AI everywhere (box title, answers, launcher). One place to change it
# once the business has a name; set ASSISTANT_NAME in .env to override without a code change.
ASSISTANT_NAME = os.environ.get("ASSISTANT_NAME", "").strip() or "Ruta"  # Jaden, 2026-12-19
# Optional emoji after the name. Off by default: Ruta's 3D avatar already shows it's a bot (Jaden, 2026-12-21).
ASSISTANT_EMOJI = os.environ.get("ASSISTANT_EMOJI", "").strip()
# AI plans a portal can be on (Platform > Portals > portal). Each portal's chat uses its plan's model;
# imports always use the Basic model. Prices: US dollars per million tokens, Anthropic list prices
# (Nov 2026), used for the monthly AI cost per portal. Cache writes cost 1.25x input, reads 0.1x.
AI_PLANS = {
    "basic": {"label": "Basic (Claude Haiku 5.5)", "model": "claude-haiku-5-5",
              "prices": {"input": 0.10, "output": 0.50, "cache_write": 0.125, "cache_read": 0.01}},
    "standard": {"label": "Standard (Claude Sonnet 5.6)", "model": "claude-sonnet-5-6",
                 "prices": {"input": 2.0, "output": 10.0, "cache_write": 2.5, "cache_read": 0.10}},
    "premium": {"label": "Premium (Claude Opus 5.6)", "model": "claude-opus-5-6",
                "prices": {"input": 4.0, "output": 20.0, "cache_write": 5.0, "cache_read": 0.20}},
}
# Models earlier chats were fixed to (a chat keeps its model), priced the same as their plan's model now.
AI_OLDER_MODELS = {"claude-sonnet-5-5": "standard", "claude-opus-5-5": "premium"}
AI_IMPORT_PLAN = "basic"

# Nightly backups (the "backup" service, scripts/backup.sh). The app only reads these to warn the
# platform admin: no backup yet, or none kept off the server. See docs/backups.md.
BACKUP_REMOTE = os.environ.get("BACKUP_REMOTE", "").strip()
BACKUPS_EXPECTED = APP_ENV != "local"
