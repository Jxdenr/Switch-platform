"""Call records included in the refusal alert and its drill-down."""
from django.db.models import Q


def eligible_calls(qs):
    # Unowned numbers sent back to Suppliers are normal traffic.
    return qs.filter(Q(number__isnull=False) | Q(billing_group__isnull=False) | Q(service="Carried on"))


def refused_calls(qs):
    from .onward import RETRY_CAUSES

    owned = Q(number__isnull=False) | Q(billing_group__isnull=False)
    codes = Q(sip_code__in=[403, 480, 503]) | Q(sip_code=404, client__isnull=False)
    known = owned & Q(refused_by_us=True) & codes
    # Older records did not retain the origin of the response. Use the
    # conservative fallback agreed for records without a bridged Client.
    older = owned & Q(refused_by_us__isnull=True, client__isnull=True, billsec=0,
                      sip_code__in=[403, 480, 503])
    # The switch tries the next Client only for these causes. An unanswered
    # carried call ending with one of them exhausted its available bridges.
    carried = Q(service="Carried on", billsec=0, hangup_cause__in=RETRY_CAUSES.split(","))
    return qs.filter(known | older | carried)
