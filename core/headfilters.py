"""Column-header filters, shared by every records table (SMS records, Call records, Outbound messages, Sent SMS).

A filterable column header is a button with a clear arrow; clicking it opens a small panel with that column's
filters. Filters in use show as removable chips in the toolbar above the table, so a filter on a hidden column
is never invisible. One look and one behaviour on every page (Jaden, 2026-12-22: "the whole platform needs to
look like one").

A page describes its filters per column:

    by_col = {"destination": [("destination", "Number", "number", None)],
              "status": [("status", "Status", "select", [(value, label, tip), ...])],
              "code": [("code", "Status code", "groups", [(group label, [(value, label, tip), ...]), ...])],
              "client": [("client", "Client", "list", [(value, label, tip), ...])]}

"number" is a phone-number box with a Starts with / Contains choice next to it (core/numsearch.py; Jaden,
2026-12-25). The choice rides in the link as <param>_match.

"list" shows the choices straight away as a clickable list with a search box (Supplier and Client columns:
Jaden, 2026-12-25, "it just needs to bring a list of clients straight away").

and calls build(request, by_col, shown_cols) for what the template needs.
"""
from datetime import timedelta

from django.utils import timezone

from core import numsearch

# Never carried as hidden fields: the toolbar's own controls, paging and export.
_OWN = ("page", "export", "date_range", "col", "range_start", "range_end")

# Quick date choices in the Date column's panel: (label, hours back, or None for "since midnight").
QUICK_DATES = [("Last hour", 1), ("Today", None), ("Last 24 hours", 24), ("Last 7 days", 24 * 7),
               ("Last 30 days", 24 * 30)]


def _label_of(kind, options, v):
    flat = [o for _, opts in options for o in opts] if kind == "groups" else options
    return next((l for k, l, *_ in flat if k == v), v)


def _keep_active(kind, options, v):
    """A dropdown always offers the value in use, even when the rows on screen no longer have it (e.g. a SIP
    code with no calls in the new date window). Otherwise it would show "Any" and the next submit would drop the
    filter while its chip still showed it. The value is shown as it came in; templates escape it."""
    if not v or kind not in ("select", "groups", "list"):
        return options
    flat = [o for _, opts in options for o in opts] if kind == "groups" else options
    if any(k == v for k, *_ in flat):
        return options
    extra = (v, v, "Not in this date range or these results.")
    return [("In use", [extra])] + list(options) if kind == "groups" else [extra] + list(options)


def _params(row):
    """The link parameters one filter row owns (a number filter also owns its Starts with / Contains choice)."""
    return [row["param"]] + ([row["match_param"]] if row["kind"] == "number" else [])


def build(request, by_col, shown_cols=None, date_col=None):
    """{"head": {col: {...}}, "active": [chips], "clear_all": query, "keep": [(k, v)], "dates": [...]}.

    shown_cols: the column keys on screen (None = all of them). Filters of hidden columns, and any other link
    parameter the page doesn't show (e.g. from a dashboard link), ride along as hidden fields so changing the
    dates or another filter keeps them.
    date_col: the column whose header offers quick date choices (Last hour, Today, ...)."""
    g = request.GET
    head, active = {}, []
    for col, filters in by_col.items():
        rows, used = [], []
        for param, label, kind, options in filters:
            v = g.get(param, "")
            options = _keep_active(kind, options or [], v)
            row = {"param": param, "label": label, "kind": kind, "options": options or [], "value": v}
            if kind == "number":
                row.update(match_param=numsearch.match_param(param), match=numsearch.mode(g, param),
                           matches=numsearch.MATCHES)
            if kind == "list":
                q = g.copy()
                q.pop("page", None)
                links = []
                for k, l, *rest in options or []:
                    q[param] = k
                    links.append({"value": k, "label": l, "tip": rest[0] if rest else "", "href": q.urlencode(),
                                  "on": k == v})
                row["links"] = links
            rows.append(row)
            extra = [row["match_param"]] if kind == "number" else []
            if v:
                used += [param] + extra
                q = g.copy()
                for k in [param, "page"] + extra:
                    q.pop(k, None)
                chip = f"{label} {numsearch.label(row['match']).lower()}" if kind == "number" else label
                active.append({"label": chip, "value": _label_of(kind, options or [], v), "clear": q.urlencode()})
        q = g.copy()
        for k in used + ["page"]:
            q.pop(k, None)
        head[col] = {"filters": rows, "on": bool(used), "clear": q.urlencode(),
                     "lists_only": bool(rows) and all(r["kind"] == "list" for r in rows)}
    q = g.copy()
    for k in [p for h in head.values() for x in h["filters"] for p in _params(x)] + ["page"]:
        q.pop(k, None)
    shown = {p for c, h in head.items() if shown_cols is None or c in shown_cols for x in h["filters"]
             for p in _params(x)}
    keep = [(k, v) for k in g if k not in shown and k not in _OWN for v in g.getlist(k) if v]
    out = {"head": head, "active": active, "clear_all": q.urlencode(), "keep": keep}
    if date_col:
        head[date_col] = {"filters": [], "on": False, "clear": "", "dates": quick_dates(request)}
    return out


def quick_dates(request):
    """[(label, query)] for the Date column's panel: each sets the date range and keeps every other filter."""
    now = timezone.localtime().replace(second=0, microsecond=0)
    out = []
    for label, hours in QUICK_DATES:
        start = now.replace(hour=0, minute=0) if hours is None else now - timedelta(hours=hours)
        q = request.GET.copy()
        for k in ("page", "range_start", "range_end"):
            q.pop(k, None)
        q["date_range"] = f"{start:%Y-%m-%d %H:%M} - {now:%Y-%m-%d %H:%M}"
        out.append((label, q.urlencode()))
    return out
