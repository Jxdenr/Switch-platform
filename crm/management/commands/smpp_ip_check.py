"""Before turning on SMPP_ONLY_KNOWN_IPS: which SMPP logins have no IP addresses yet.

With the setting on, port 2775 answers only addresses written on an enabled login, so a login with a
blank IP list can no longer bind. Fill those in first (or disable logins nobody uses)."""
from django.conf import settings
from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = "List SMPP logins with no allowed IPs, and the addresses they last bound from."

    def handle(self, *args, **opts):
        from crm.models import SmppUser
        from core.iplock import entries
        state = "ON" if settings.SMPP_ONLY_KNOWN_IPS else "off"
        self.stdout.write(f"SMPP_ONLY_KNOWN_IPS is {state}.")
        # Platform-level report across every portal: unscoped on purpose.
        users = SmppUser.unscoped.filter(enabled=True).select_related("account", "account__tenant")
        blank = [u for u in users if not entries(u.ip)]
        for u in users:
            if entries(u.ip):
                self.stdout.write(f"  ok     {u.account.tenant} / {u.account} / {u.username}: {u.ip}")
        for u in blank:
            from monitor.models import BindEvent
            seen = sorted(set(BindEvent.unscoped.filter(kind=BindEvent.SMPP_USER, bind_id=u.pk, event=BindEvent.UP)
                              .exclude(ip="").values_list("ip", flat=True)[:200]))
            last = f" (last bound from {', '.join(seen)})" if seen else ""
            self.stdout.write(f"  NO IPs {u.account.tenant} / {u.account} / {u.username}{last}")
        if blank:
            self.stdout.write(f"{len(blank)} login(s) would be cut off. Add their IPs before turning it on.")
        else:
            self.stdout.write("Every enabled login has IPs. Safe to set SMPP_ONLY_KNOWN_IPS=1.")
