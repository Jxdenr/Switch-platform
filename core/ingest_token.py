"""The shared secret machines (FreeSWITCH, Jasmin, the CDR retry loop) send to our receivers.

Senders always use INGEST_TOKEN. Receivers also accept INGEST_TOKEN_PREVIOUS while it is set, so
the token can be rotated without refusing records still being sent with the old one
(docs/voice-switch.md, "Rotate INGEST_TOKEN").
"""
import base64
import binascii
import hmac

from django.conf import settings


def accepted(presented):
    """True if the presented token is the current one, or the previous one during a rotation."""
    if not isinstance(presented, str) or not presented:
        return False
    got = presented.encode()
    ok = False
    for token in (settings.INGEST_TOKEN, getattr(settings, "INGEST_TOKEN_PREVIOUS", "")):
        if token:  # an empty token never matches, not even an empty credential
            ok |= hmac.compare_digest(got, token.encode())  # check both: constant work either way
    return ok


def basic_accepted(header, user="cdr"):
    """HTTP Basic "<user>:<token>" (FreeSWITCH mod_json_cdr and its retry loop)."""
    scheme, _, value = (header or "").partition(" ")
    if scheme.lower() != "basic":
        return False
    try:
        decoded = base64.b64decode(value.strip(), validate=True).decode()
    except (binascii.Error, UnicodeDecodeError, ValueError):
        return False
    name, sep, token = decoded.partition(":")
    return bool(sep) and hmac.compare_digest(name.encode(), user.encode()) and accepted(token)
