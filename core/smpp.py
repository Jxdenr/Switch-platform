"""SMPP length limits, shared by every form that takes SMPP login details.

SMPP sends these as C-strings with a fixed maximum size that includes the closing null byte,
so the usable length is one less than the size in the spec (SMPP 3.4, section 4.1):
  system_id (username) 16 -> 15 characters, password 9 -> 8, system_type 13 -> 12.
A longer value is cut short by the other side's software, so the login silently fails.
The database columns stay a character longer so older saved values still load; the form
then asks for a shorter one.
"""
from django.core.validators import MaxLengthValidator

USERNAME_MAX, PASSWORD_MAX, SYSTEM_TYPE_MAX = 15, 8, 12


def _limit(n, what):
    return MaxLengthValidator(n, message=f"SMPP allows {what} of {n} characters at most. "
                                         f"Longer ones get cut short and the login fails. "
                                         f"Ask for a shorter one.")


USERNAME_LIMIT = [_limit(USERNAME_MAX, "a username")]
PASSWORD_LIMIT = [_limit(PASSWORD_MAX, "a password")]
SYSTEM_TYPE_LIMIT = [_limit(SYSTEM_TYPE_MAX, "a system type")]
