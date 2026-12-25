"""Find anything: one search over numbers, billing groups, suppliers and clients.

Results come only from the signed-in user's own portal (the tenant-scoped managers do that), and
only from the areas that login can open:

* Numbers and billing groups need the Numbers area; suppliers and clients need Customers.
* Client-portal logins only find their own allocated numbers, nothing else.
* Platform admins have no portal, so they get nothing here.
"""
from urllib.parse import urlencode

from django.db.models import Exists, OuterRef, Q

from core.access import can, client_account, is_platform_admin, is_team

LIMIT = 6        # rows per group in the drop-down
PAGE_LIMIT = 25  # rows per group on the full results page


def _see_all(path, q):
    return f"{path}?{urlencode({'q': q})}"


def find(user, q, limit=LIMIT):
    """A list of groups: {"key", "title", "why", "rows": [{"label", "sub", "url"}], "total", "all_url"}.
    Groups with no matches are left out."""
    from crm.models import Account
    from inventory import services
    from inventory.models import Allocation, BillingGroup, Number

    q = (q or "").strip()
    if len(q) < 2 or is_platform_admin(user):
        return []
    digits = services.normalise(q)
    # Treat it as a phone number only if it's mostly digits ("+44 7700", "07700-900"), not a name.
    looks_like_number = len(digits) >= 2 and len(digits) >= sum(c.isalpha() for c in q) * 2
    groups = []
    own = client_account(user)

    def add(key, title, why, qs, row, all_url):
        total = qs.count()
        if total:
            groups.append({"key": key, "title": title, "why": why, "total": total, "all_url": all_url,
                           "rows": [row(o) for o in qs[:limit]]})

    if looks_like_number and (own or can(user, "numbers")):
        nums = Number.objects.filter(number__contains=digits).select_related(
            "billing_group__supplier", "billing_group__country").order_by("number")
        if own:
            nums = nums.filter(allocations__client=own, allocations__ends_at__isnull=True).distinct()

            def num_row(n):
                return {"label": "+" + n.number, "sub": n.billing_group.country.name,
                        "url": _see_all("/numbers/", n.number)}
        else:
            nums = nums.annotate(taken=Exists(Allocation.objects.filter(number=OuterRef("pk"),
                                                                        ends_at__isnull=True)))

            def num_row(n):
                state = "Blocked" if n.blocked else ("Allocated" if n.taken else "Free")
                return {"label": "+" + n.number, "sub": f"{state} · {n.billing_group.title}",
                        "url": _see_all("/numbers/", n.number)}
        add("numbers", "Your numbers" if own else "Numbers",
            "Phone numbers containing what you typed." if not own else "Your numbers containing what you typed.",
            nums, num_row, _see_all("/numbers/", digits) + "&q_match=contains")  # same match as the counts here

    if not is_team(user):
        return groups

    if can(user, "numbers"):
        bgs = (BillingGroup.objects.filter(Q(title__icontains=q) | Q(network__icontains=q)
                                           | Q(country__name__icontains=q))
               .select_related("supplier", "country").order_by("title"))
        add("groups", "Billing groups", "Number ranges whose name, network or country matches.", bgs,
            lambda g: {"label": g.title, "sub": f"{g.country.name} · from {g.supplier.title}",
                       "url": f"/billing-groups/{g.pk}/"},
            _see_all("/billing-groups/", q))

    if can(user, "customers"):
        match = Q(title__icontains=q) | Q(tags__icontains=q)
        for key, title, why, flt, path in (
                ("suppliers", "Suppliers", "Companies that send traffic to your numbers.", {"is_supplier": True},
                 "/suppliers/"),
                ("clients", "Clients", "Companies you pass traffic on to.", {"is_client": True}, "/clients/")):
            accs = Account.objects.filter(match, **flt).order_by("title")
            add(key, title, why, accs,
                lambda a: {"label": a.title, "sub": ("Active" if a.active else "Inactive")
                           + (f" · {a.tags}" if a.tags else ""), "url": f"/accounts/{a.pk}/"},
                _see_all(path, q))
    return groups
