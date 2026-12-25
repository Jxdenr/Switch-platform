"""Searching records by phone number: "Starts with" or "Contains" (Jaden, 2026-12-25).

One rule on every page (SMS records, Call records, Outbound messages, Sent SMS, replies, Numbers):
- "+44 7700-900", "0044 7700 900" and "447700900" are the same search: spaces, dashes, dots, brackets, a leading
  + and a leading 00 are ignored.
- "Starts with" matches numbers stored with or without a leading +.
- A search that has no digits at all (a stray "+", a typo) matches NOTHING. It used to turn into an empty
  search that matched every record, so the page looked like it had ignored the filter.
- Sender IDs can be words ("BANK"), so sender searches with letters match the text as typed, any case.
"""
import re
import unicodedata

from django.db.models import Q

STARTS, CONTAINS = "starts", "contains"
DEFAULT = STARTS
MATCHES = [(STARTS, "Starts with", "Only numbers that begin with what you type, e.g. 44 finds UK numbers."),
           (CONTAINS, "Contains", "Numbers with what you type anywhere in them.")]
_FORMAT = re.compile(r"[\s\-().+]")


def match_param(param):
    """The link parameter that holds the Starts with / Contains choice for a number filter."""
    return f"{param}_match"


def mode(get, param):
    """The choice in use for `param`: Starts with unless the link says Contains."""
    return CONTAINS if get.get(match_param(param)) == CONTAINS else DEFAULT


def label(mode_):
    return dict((k, l) for k, l, _ in MATCHES)[mode_]


def digits(raw):
    """'+44 7700-900' -> '447700900', '0044…' -> '44…'. '' when what was typed isn't a number."""
    s = _FORMAT.sub("", (raw or "").strip())
    if s and all(ch.isdecimal() for ch in s):  # Arabic or full-width digits: the same number in ASCII (#398)
        s = "".join(str(unicodedata.decimal(ch)) for ch in s)
    if s.startswith("00"):
        s = s[2:]
    return s if s.isascii() and s.isdigit() else ""


def number_q(field, raw, mode_=DEFAULT, words_ok=False):
    """A Q for `field` matching what was typed, or None when it can match nothing.

    words_ok: the field can hold letters (a sender ID), so a search with letters matches the text as typed."""
    raw = (raw or "").strip()
    d = digits(raw)
    if d:
        if mode_ == CONTAINS:
            return Q(**{f"{field}__contains": d})
        return Q(**{f"{field}__startswith": d}) | Q(**{f"{field}__startswith": "+" + d})
    if words_ok and re.search(r"[^\W\d_]", raw):
        return Q(**{f"{field}__icontains" if mode_ == CONTAINS else f"{field}__istartswith": raw})
    return None


def filter_number(qs, field, get, param, words_ok=False):
    """qs narrowed by the number filter `param` in the link (with its Starts with / Contains choice).
    No filter in the link: qs unchanged. A filter that can't be a number: no rows."""
    raw = get.get(param, "")
    if not raw.strip():
        return qs
    q = number_q(field, raw, mode(get, param), words_ok)
    return qs.filter(q) if q is not None else qs.none()
