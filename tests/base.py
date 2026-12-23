"""Every test runs inside a portal, as the web app does for a signed-in user."""
from django.contrib.auth.models import User

from core import tenancy
from core.models import Profile, SECTION_KEYS, Tenant


def make_portal(name="Test portal", **kw):
    kw.setdefault("company_name", "Test Co")
    return Tenant.objects.create(name=name, **kw)


def make_login(username, tenant, role="owner", password="pass-12345678", **profile):
    """A login in `tenant`. Members get every section and edit rights unless told otherwise."""
    with tenancy.use_tenant(tenant):
        u = User.objects.create_user(username, f"{username}@example.com", password)
    if role == Profile.ROLE_MEMBER:
        profile.setdefault("sections", SECTION_KEYS)
        profile.setdefault("can_edit", True)
    from core.terms import VERSION
    profile.setdefault("terms_version", VERSION)  # already agreed to the Terms (tests/test_terms.py checks the step)
    Profile.objects.filter(user=u).update(tenant=tenant, role=role, **profile)
    u.refresh_from_db()
    return u


class PortalMixin:
    """Creates self.tenant and makes it the current portal for the whole test."""

    def _pre_setup(self, *a, **kw):
        super()._pre_setup(*a, **kw)
        from wholesale.engine import clear_stats_cache
        clear_stats_cache()  # routing stats are kept for a minute; ids repeat between tests
        self.tenant = make_portal()
        self._tenant_token = tenancy.activate(self.tenant.pk)

    def _post_teardown(self, *a, **kw):
        tenancy.deactivate(self._tenant_token)
        super()._post_teardown(*a, **kw)


def stop_loop(loop, thread):
    """Stop a background event loop running an SMPP server or router. First close the database
    connection its worker thread opened (sync_to_async), or PostgreSQL can't drop the test database
    at the end of the run ("being accessed by other users")."""
    import asyncio

    from asgiref.sync import sync_to_async
    from django.db import connections
    # Only PostgreSQL: the SQLite test database lives in memory and closing a thread's connection
    # there can drop data the next test still needs.
    if connections["default"].vendor != "sqlite":
        asyncio.run_coroutine_threadsafe(sync_to_async(connections.close_all)(), loop).result(5)
    loop.call_soon_threadsafe(loop.stop)
    thread.join(2)


def public_dns(testcase, ip="93.184.216.34"):
    """Make every host name resolve to one public address for this test (#360). Tests that run with live
    behaviour (APP_ENV=production) go through the customer URL guard, which resolves names; without this
    they depended on real DNS."""
    import socket
    from unittest import mock

    def fake(host, port, *a, **k):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port or 0))]
    patcher = mock.patch("core.environment.socket.getaddrinfo", side_effect=fake)
    patcher.start()
    testcase.addCleanup(patcher.stop)
