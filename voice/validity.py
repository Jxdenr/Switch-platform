"""Is a dialled number a real phone number? Used for a Supplier's calls to numbers that aren't ours when
"Connect calls to invalid numbers" is on (Account.voice_invalid_ivr).

A number is invalid when its country code doesn't exist, its length is wrong for that country, or the
length is right but no operator range there starts that way. The check uses Google's numbering-plan data
(phonenumbers). Keep that library current: countries change their plans (Gambia moved mobiles from 7 to 9
digits in Sept 2026), and an old copy would call good numbers invalid.
"""
import re

import phonenumbers
from phonenumbers import ValidationResult as R

UNKNOWN_CODE = "Unknown country code"
TOO_SHORT = "Too short for its country"
TOO_LONG = "Too long for its country"
WRONG_LENGTH = "Wrong length for its country"
NOT_ASSIGNED = "Right length, but not a range in use"
NOT_A_NUMBER = "Not a phone number"

# Numbering-plan changes newer than the library's data. Checked first: a match is valid.
# Gambia, 4 Sept 2026: mobiles went from 7 to 9 digits (operator digit 8x in front of the old number).
# PURA notice: https://pura.gm/public-notice-migration-of-the-national-mobile-numbering-plan-from-7-digit-to-9-digit-format/
NEWER_PLANS = [(re.compile(r"^2208\d{8}$"), "GM")]

REASONS = [UNKNOWN_CODE, TOO_SHORT, TOO_LONG, WRONG_LENGTH, NOT_ASSIGNED, NOT_A_NUMBER]
# Short keys the switch carries on the call (voice/dialplan.py) and back in its call record.
KEYS = {"unknown_code": UNKNOWN_CODE, "too_short": TOO_SHORT, "too_long": TOO_LONG, "wrong_length": WRONG_LENGTH,
        "not_assigned": NOT_ASSIGNED, "not_a_number": NOT_A_NUMBER}
KEY_FOR = {v: k for k, v in KEYS.items()}


def shared_code_region(n):
    """The country of a parsed number, valid or not. Country codes several countries share (+1 NANP, +7,
    +44, +262, +290, +358 ...) are told apart by each country's leading digits in the numbering plan (e.g.
    +1 242 Bahamas, +1 758 St Lucia, +7 7 Kazakhstan), so an invalid number still gets its own country's
    menu and rate. Where no country's leading digits match (e.g. a +1 number that isn't in any Caribbean
    area code, so US or Canada), it falls back to the code's main country (US, RU, GB ...). "" when the
    country code doesn't exist."""
    from phonenumbers.phonemetadata import PhoneMetadata
    main = phonenumbers.region_code_for_country_code(n.country_code)
    if main in (None, "ZZ", "001"):
        return ""
    regions = phonenumbers.region_codes_for_country_code(n.country_code)
    if len(regions) > 1:
        national = phonenumbers.national_significant_number(n)
        for r in regions:
            meta = PhoneMetadata.metadata_for_region(r)
            if r != main and meta and meta.leading_digits and re.match(meta.leading_digits, national):
                return r
        if phonenumbers.is_valid_number(n):
            return phonenumbers.region_code_for_number(n) or main
    return main


def check(digits):
    """(reason, ISO country code) for an international number in digits. reason is "" when it's valid.
    The country is "" when the country code doesn't exist."""
    digits = (digits or "").strip().lstrip("+")
    if not digits.isdigit() or len(digits) > 17:
        return NOT_A_NUMBER, ""
    for pattern, region in NEWER_PLANS:
        if pattern.match(digits):
            return "", region
    try:
        n = phonenumbers.parse("+" + digits, None)
    except phonenumbers.NumberParseException:
        return UNKNOWN_CODE, ""
    region = shared_code_region(n)
    possible = phonenumbers.is_possible_number_with_reason(n)
    reason = {R.INVALID_COUNTRY_CODE: UNKNOWN_CODE, R.TOO_SHORT: TOO_SHORT, R.TOO_LONG: TOO_LONG,
              R.INVALID_LENGTH: WRONG_LENGTH}.get(possible)
    if reason:
        return reason, region if reason != UNKNOWN_CODE else ""
    if not phonenumbers.is_valid_number(n):
        return NOT_ASSIGNED, region
    # Shared country codes (+1, +7, +44 ...): the exact country the number belongs to.
    return "", phonenumbers.region_code_for_number(n) or region
