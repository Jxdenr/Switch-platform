"""OAuth 2.1 for the Claude connector: discovery, client registration, the Allow page, tokens.

Follows what Claude's connector client expects (claude.com/docs/connectors/building/authentication):
* /mcp answers 401 with a pointer to the protected resource metadata;
* authorization server metadata at /.well-known/oauth-authorization-server, with a registration
  endpoint (RFC 7591 dynamic client registration), S256 PKCE only, public clients (no secret);
* redirect URIs: Claude's https://claude.ai/api/mcp/auth_callback, or a loopback address on any
  port for Claude Code;
* the token endpoint takes form-encoded bodies, rotates refresh tokens and answers invalid_grant
  when one is no longer valid.

The Allow page is a normal portal page, so the person signs in the usual way (lockout, two-factor,
IP lock, Terms) before they see it.
"""
import base64
import hashlib
import json
import secrets
from urllib.parse import urlencode, urlparse

from django.contrib.auth.decorators import login_not_required
from django.db import transaction
from django.http import HttpResponseRedirect, JsonResponse
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods

from core.access import client_account, is_owner, is_platform_admin, role
from core.models import log

from .models import CODE_LIFETIME, AuthCode, Client, Grant, Token, digest, new_secret

SCOPE = "switch"
CLAUDE_CALLBACK = "https://claude.ai/api/mcp/auth_callback"
LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "[::1]", "::1"}


def base_url(request):
    return f"{request.scheme}://{request.get_host()}"


def resource_url(request):
    return base_url(request) + "/mcp"


def _json(data, status=200, **headers):
    resp = JsonResponse(data, status=status)
    resp["Cache-Control"] = "no-store"
    resp["Access-Control-Allow-Origin"] = "*"
    for k, v in headers.items():
        resp[k.replace("_", "-")] = v
    return resp


def _error(code, description, status=400):
    return _json({"error": code, "error_description": description}, status=status)


# --- Discovery --------------------------------------------------------------------------------

@login_not_required
def protected_resource(request, suffix=""):
    return _json({"resource": resource_url(request),
                  "authorization_servers": [base_url(request)],
                  "scopes_supported": [SCOPE],
                  "bearer_methods_supported": ["header"],
                  "resource_name": "Switch portal"})


@login_not_required
def authorization_server(request, suffix=""):
    b = base_url(request)
    return _json({"issuer": b,
                  "authorization_endpoint": b + "/oauth/authorize",
                  "token_endpoint": b + "/oauth/token",
                  "registration_endpoint": b + "/oauth/register",
                  "revocation_endpoint": b + "/oauth/revoke",
                  "response_types_supported": ["code"],
                  "grant_types_supported": ["authorization_code", "refresh_token"],
                  "code_challenge_methods_supported": ["S256"],
                  "token_endpoint_auth_methods_supported": ["none"],
                  "revocation_endpoint_auth_methods_supported": ["none"],
                  "scopes_supported": [SCOPE]})


# --- Registration (RFC 7591) ------------------------------------------------------------------

def redirect_ok(uri):
    """Claude's own callback, or a loopback address (Claude Code; any port). Nothing else."""
    if uri == CLAUDE_CALLBACK:
        return True
    try:
        u = urlparse(uri)
    except ValueError:
        return False
    return u.scheme == "http" and (u.hostname or "") in LOOPBACK_HOSTS and not u.username


def redirect_registered(client, uri):
    """Exact match, except a loopback address matches whatever port it uses (RFC 8252 7.3)."""
    if uri in client.redirect_uris:
        return True
    u = urlparse(uri)
    if u.scheme != "http" or (u.hostname or "") not in LOOPBACK_HOSTS:
        return False
    for r in client.redirect_uris:
        p = urlparse(r)
        if p.scheme == "http" and p.hostname in LOOPBACK_HOSTS and p.path == u.path:
            return True
    return False


@csrf_exempt
@login_not_required
@require_http_methods(["POST", "OPTIONS"])
def register(request):
    if request.method == "OPTIONS":
        return _preflight()
    try:
        body = json.loads(request.body or b"{}")
    except (ValueError, UnicodeDecodeError):
        return _error("invalid_client_metadata", "The body must be JSON.")
    uris = body.get("redirect_uris")
    if not isinstance(uris, list) or not uris or len(uris) > 10:
        return _error("invalid_redirect_uri", "Give one to ten redirect_uris.")
    bad = [u for u in uris if not isinstance(u, str) or not redirect_ok(u)]
    if bad:
        return _error("invalid_redirect_uri",
                      f"Only Claude's callback ({CLAUDE_CALLBACK}) or a loopback address can be used.")
    method = body.get("token_endpoint_auth_method", "none")
    if method != "none":
        return _error("invalid_client_metadata", "Only public clients (token_endpoint_auth_method none) are supported.")
    c = Client.objects.create(client_id=new_secret("swc"), name=str(body.get("client_name") or "")[:120],
                              redirect_uris=uris)
    return _json({"client_id": c.client_id, "client_id_issued_at": int(c.created_at.timestamp()),
                  "client_name": c.name, "redirect_uris": uris, "grant_types": ["authorization_code", "refresh_token"],
                  "response_types": ["code"], "token_endpoint_auth_method": "none"}, status=201)


def _preflight():
    resp = _json({})
    resp["Access-Control-Allow-Methods"] = "POST, OPTIONS"
    resp["Access-Control-Allow-Headers"] = "Content-Type, Authorization"
    return resp


# --- The Allow page ---------------------------------------------------------------------------

def _back(redirect_uri, **params):
    sep = "&" if "?" in redirect_uri else "?"
    return HttpResponseRedirect(redirect_uri + sep + urlencode({k: v for k, v in params.items() if v is not None}))


def who_label(user):
    if client_account(user):
        return f"a client login for {client_account(user)}: only that account's own data"
    if is_owner(user):
        return "the portal owner: everything in the portal"
    return "a team member: only the areas your owner gave you" + (
        ", and you can change things" if user.profile.can_edit else ", read only")


@require_http_methods(["GET", "POST"])
def authorize(request):
    """Signed-in portal users only (the login middleware sends anyone else to sign in first)."""
    q = request.POST if request.method == "POST" else request.GET
    client = Client.objects.filter(client_id=q.get("client_id", "")).first()
    redirect_uri = q.get("redirect_uri", "")
    if not client or not redirect_registered(client, redirect_uri):
        # Never redirect to an address we can't vouch for.
        return render(request, "connector/authorize_error.html",
                      {"reason": "This connection link isn't valid. Remove the connector in Claude and add it again."},
                      status=400)
    state = q.get("state")
    if q.get("response_type") != "code":
        return _back(redirect_uri, error="unsupported_response_type", state=state)
    challenge, method = q.get("code_challenge", ""), q.get("code_challenge_method", "")
    if not challenge or method != "S256" or not 43 <= len(challenge) <= 128:
        return _back(redirect_uri, error="invalid_request", error_description="PKCE with S256 is required.",
                     state=state)
    user = request.user
    tenant = getattr(request, "tenant", None)
    if is_platform_admin(user) or role(user) is None or tenant is None:
        return render(request, "connector/authorize_error.html",
                      {"reason": "Platform admin logins have no portal of their own. Sign in with a portal login "
                                 "to connect Claude."}, status=403)
    if not tenant.claude_connector:
        return render(request, "connector/authorize_error.html",
                      {"reason": "The Claude connector is switched off for this portal. The portal owner can "
                                 "switch it on under Help, Claude connector."}, status=403)
    host = urlparse(redirect_uri).hostname
    if request.method == "POST":
        if request.POST.get("action") != "allow":
            return _back(redirect_uri, error="access_denied", state=state)
        code = secrets.token_urlsafe(32)
        AuthCode.objects.create(code_hash=digest(code), client=client, user=user, redirect_uri=redirect_uri,
                                code_challenge=challenge, scope=SCOPE,
                                read_only=request.POST.get("read_only") == "1" or tenant.claude_read_only,
                                expires_at=timezone.now() + CODE_LIFETIME)
        log(user, "connector.allow", client.name or "Claude", via="connector", app=client.name, to=host,
            read_only=request.POST.get("read_only") == "1" or tenant.claude_read_only)
        return _back(redirect_uri, code=code, state=state)
    return render(request, "connector/authorize.html", {
        "client": client, "host": host, "portal_read_only": tenant.claude_read_only,
        "private": tenant.claude_private_data, "loopback": host in LOOPBACK_HOSTS, "who": who_label(user),
        "params": {k: q.get(k, "") for k in ("client_id", "redirect_uri", "response_type", "state",
                                             "code_challenge", "code_challenge_method", "scope", "resource")}})


# --- Tokens -----------------------------------------------------------------------------------

def _pkce_ok(verifier, challenge):
    if not verifier or not 43 <= len(verifier) <= 128:
        return False
    calc = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return secrets.compare_digest(calc, challenge)


def _tokens(grant):
    access, refresh = Token.issue(grant)
    from .models import ACCESS_LIFETIME
    return _json({"access_token": access, "token_type": "Bearer", "expires_in": int(ACCESS_LIFETIME.total_seconds()),
                  "refresh_token": refresh, "scope": SCOPE})


def _login_still_ok(user):
    p = getattr(user, "profile", None)
    return bool(user.is_active and p and p.tenant and p.tenant.active and p.tenant.claude_connector)


@csrf_exempt
@login_not_required
@require_http_methods(["POST", "OPTIONS"])
def token(request):
    if request.method == "OPTIONS":
        return _preflight()
    p = request.POST
    client = Client.objects.filter(client_id=p.get("client_id", "")).first()
    grant_type = p.get("grant_type")
    if grant_type == "authorization_code":
        with transaction.atomic():
            ac = (AuthCode.objects.select_for_update().select_related("user", "client")
                  .filter(code_hash=digest(p.get("code", ""))).first())
            if not ac or ac.used or ac.expires_at <= timezone.now():
                return _error("invalid_grant", "That sign-in code is unknown, used or expired.")
            ac.used = True
            ac.save(update_fields=["used"])
        if client is not None and ac.client_id != client.pk:
            return _error("invalid_grant", "That code was issued to another app.")
        if p.get("redirect_uri", ac.redirect_uri) != ac.redirect_uri:
            return _error("invalid_grant", "redirect_uri doesn't match.")
        if not _pkce_ok(p.get("code_verifier", ""), ac.code_challenge):
            return _error("invalid_grant", "PKCE check failed.")
        if not _login_still_ok(ac.user):
            return _error("invalid_grant", "This login can't use the connector now.")
        grant = Grant.objects.create(client=ac.client, user=ac.user, tenant=ac.user.profile.tenant,
                                     read_only=ac.read_only)
        return _tokens(grant)
    if grant_type == "refresh_token":
        with transaction.atomic():
            t = Token.find(p.get("refresh_token", ""), Token.REFRESH)
            if t:
                t = Token.objects.select_for_update().select_related("grant", "grant__user").get(pk=t.pk)
            if not t or t.used:
                if t and t.used:
                    # A refresh token used twice may have been copied: end the whole connection.
                    Grant.objects.filter(pk=t.grant_id).update(revoked_at=timezone.now())
                return _error("invalid_grant", "That refresh token is no longer valid. Connect again.")
            if client is not None and t.grant.client_id != client.pk:
                return _error("invalid_grant", "That token was issued to another app.")
            t.used = True
            t.save(update_fields=["used"])
        if not _login_still_ok(t.grant.user) or t.grant.user.profile.tenant_id != t.grant.tenant_id:
            return _error("invalid_grant", "This login can't use the connector now.")
        return _tokens(t.grant)
    return _error("unsupported_grant_type", "Use authorization_code or refresh_token.")


@csrf_exempt
@login_not_required
@require_http_methods(["POST", "OPTIONS"])
def revoke(request):
    if request.method == "OPTIONS":
        return _preflight()
    raw = request.POST.get("token", "")
    t = Token.find(raw, Token.REFRESH) or Token.find(raw, Token.ACCESS)
    if t:
        Grant.objects.filter(pk=t.grant_id).update(revoked_at=timezone.now())
    return _json({})
