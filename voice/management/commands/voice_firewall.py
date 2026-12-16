"""Print the firewall (ufw) rules that open the voice switch to the carriers we have, and nobody else.

    python manage.py voice_firewall            # the rules for every portal's Suppliers and Clients

SIP (UDP 5060) is opened only to the IPs listed on accounts: Suppliers' Origination IPs (calls come from
there) and Clients' Termination IPs (we send calls there; their replies and hang-ups come back from them).
Audio (RTP, UDP 16384-32767) is opened to everyone by default, because carriers often send audio from
other addresses than their SIP, and limiting it is the usual cause of calls with no sound. The switch
only takes audio on the ports it handed out for a call, so open RTP ports aren't a way in.
--rtp-listed-only limits audio to the same IPs as SIP, if a carrier confirms their media IPs are those.

It only prints. Run the lines on the server (sudo), then `sudo ufw status numbered` to check. Run again
after adding a Supplier or Client with new IPs."""
import ipaddress

from django.core.management.base import BaseCommand

PORT_SIP, RTP = "5060", "16384:32767"


def _ip(value):
    host = (value or "").strip()
    if host.startswith("["):
        host = host[1:].split("]")[0]
    elif host.count(":") == 1:
        host = host.split(":")[0]
    try:
        return str(ipaddress.ip_address(host))
    except ValueError:
        return None  # a host name: can't go in a firewall rule


class Command(BaseCommand):
    help = "Print ufw rules opening SIP to listed carrier IPs only (and audio)."

    def add_arguments(self, parser):
        parser.add_argument("--rtp-listed-only", action="store_true",
                            help="Also limit audio (RTP) to the listed IPs.")

    def handle(self, *args, **opts):
        from crm.models import OriginationIp, TerminationIp
        found, names = {}, []
        for o in OriginationIp.unscoped.select_related("account"):
            found.setdefault(str(o.ip), set()).add(f"{o.account.title} (Supplier)")
        for t in TerminationIp.unscoped.select_related("account"):
            ip = _ip(t.ip)
            if ip:
                found.setdefault(ip, set()).add(f"{t.account.title} (Client)")
            else:
                names.append(f"{t.account.title}: {t.ip}")
        w = self.stdout.write
        if not found:
            w("# No Origination or Termination IPs on any account yet: nothing to open.")
            return
        w(f"# {len(found)} carrier IP{'s' if len(found) != 1 else ''}. SIP {PORT_SIP}/udp only from these:")
        for ip in sorted(found, key=lambda x: ipaddress.ip_address(x)):
            who = ", ".join(sorted(found[ip]))[:200].replace("'", "")
            w(f"ufw allow proto udp from {ip} to any port {PORT_SIP} comment 'SIP {who}'")
            if opts["rtp_listed_only"]:
                w(f"ufw allow proto udp from {ip} to any port {RTP} comment 'RTP {who}'")
        if not opts["rtp_listed_only"]:
            w(f"# Audio from anywhere (see the note at the top of voice/management/commands/voice_firewall.py):")
            w(f"ufw allow proto udp to any port {RTP} comment 'RTP audio'")
        for n in names:
            w(f"# Not added (a host name, not an IP; add its IP by hand if it sends us SIP): {n}")
