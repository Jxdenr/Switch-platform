"""Django system checks for settings an operator must fill in on live (`manage.py check`, deploy preflight)."""
from django.conf import settings
from django.core.checks import Warning, register


@register()
def voice_own_ips(app_configs=None, **kwargs):
    """#370: without this switch's own SIP address, the #355 rule can't stop a portal pointing a voice
    address at our own public IP (calls looping back into us)."""
    from core.environment import is_production
    if not is_production() or getattr(settings, "VOICE_OWN_IPS", None):
        return []
    return [Warning("VOICE_OWN_IPS is empty: set it (or VOICE_PUBLIC_IP) in .env to this server's public SIP IP.",
                    hint="Live: VOICE_OWN_IPS=15.235.120.18. See docs/environments.md, Voice addresses on live.",
                    id="switch.W001")]
