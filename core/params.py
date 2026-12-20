"""Reading numbers out of a page address (?supplier=12&page=3) safely.

Filters and page links can be edited by hand, cut short when copied, or left over from an old
bookmark. A bad value must show an empty list or the default, never a server error.
"""
MAX_ID = 2 ** 63 - 1  # biggest id PostgreSQL can store


def as_id(value):
    """A record id, or None if the value isn't one (letters, negative, too big, blank)."""
    try:
        n = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    return n if 0 < n <= MAX_ID else None


def as_int(value, default, lo=None, hi=None):
    """A whole number kept between lo and hi, or the default if the value isn't a number."""
    try:
        n = int(str(value).strip())
    except (TypeError, ValueError):
        return default
    if lo is not None and n < lo:
        return lo
    if hi is not None and n > hi:
        return hi
    return n


def filter_id(qs, field, value):
    """qs filtered to field == the id in value. A value that isn't an id matches nothing."""
    n = as_id(value)
    return qs.filter(**{field: n}) if n is not None else qs.none()


def valid_ids(values):
    """Keep only valid record ids from a multi-select form."""
    return [n for value in values if (n := as_id(value)) is not None]


def safe_back(request, fallback):
    """Accept only a return address on this host, using the normal route otherwise."""
    from django.utils.http import url_has_allowed_host_and_scheme

    back = request.POST.get("back", "")
    if back.startswith(("/", "http://", "https://")) and url_has_allowed_host_and_scheme(
            back, {request.get_host()}, require_https=request.is_secure()):
        return back
    return fallback
