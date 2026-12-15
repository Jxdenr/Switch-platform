"""Check or run an import.

Both do exactly the same work inside one database transaction. A check then rolls everything
back, so what the check report says is what the import will do. Each row has its own savepoint,
so one bad row is reported and skipped without spoiling the rest.
"""
from django.db import transaction
from django.utils import timezone

from core.models import log
from . import kinds as K

MAX_PROBLEMS = 500


class Context:
    def __init__(self, batch, user):
        self.update = batch.existing == batch.UPDATE
        self.keep_on_off = batch.connections == batch.AS_FILE
        self.user = user
        self.lookups = K.Lookups()
        self.counts = {}
        self.problems = []
        self.problem_total = 0
        self.notes = []
        self.pending_numbers = []
        self.numbers_seen = set()
        self.allocated = 0
        self.made = {"customers": set(), "vendors": set()}
        self.row_ref = None
        self.connections = {"smpp_logins": [], "connections": [], "endpoints": []}

    def enabled(self, value, default):
        """Connections start switched off unless the person chose to keep the file's setting."""
        if not self.keep_on_off:
            return False
        return K.yes_no(value, default, "On")

    def count(self, ref, status):
        c = self.counts.setdefault(ref[0], {"new": 0, "updated": 0, "kept": 0, "problems": 0})
        c[status] += 1

    def problem(self, ref, msg):
        self.count(ref, "problems")
        self.problem_total += 1
        if len(self.problems) < MAX_PROBLEMS:
            self.problems.append({"kind": ref[0], "sheet": ref[1], "row": ref[2], "msg": msg})

    def make_customer(self, acc):
        from wholesale.models import Customer
        if not Customer.objects.filter(account=acc).exists():
            Customer.objects.create(account=acc)
            self.made["customers"].add(acc.title)

    def make_vendor(self, acc):
        from wholesale.models import Vendor
        if not Vendor.objects.filter(account=acc).exists():
            Vendor.objects.create(account=acc)
            self.made["vendors"].add(acc.title)


class _Rollback(Exception):
    pass


def ordered_sheets(batch):
    """Sheets in the order things depend on each other: companies first, numbers after groups."""
    order = {k.key: i for i, k in enumerate(K.KINDS)}
    return sorted([s for s in batch.sheets if s.get("kind") in K.BY_KEY], key=lambda s: order[s["kind"]])


def run(batch, user, commit=False, strict=False):
    """Returns the report. With commit=False nothing is saved. With strict=True a single problem row
    means nothing is saved at all (the setup API's all-or-nothing writes)."""
    ctx = Context(batch, user)
    saved = False
    try:
        with transaction.atomic():
            for s in ordered_sheets(batch):
                kind = K.BY_KEY[s["kind"]]
                mapping = s.get("mapping") or []
                ctx.counts.setdefault(kind.key, {"new": 0, "updated": 0, "kept": 0, "problems": 0})
                numbers = s.get("row_numbers") or range(2, len(s["rows"]) + 2)
                for i, row in zip(numbers, s["rows"]):
                    values = {}
                    for j, key in enumerate(mapping):
                        if key and j < len(row) and row[j] != "" and key not in values:
                            values[key] = row[j]
                    if not values:
                        continue
                    ref = ctx.row_ref = (kind.key, s["name"], i)
                    try:
                        with transaction.atomic():
                            status, obj = kind.apply(ctx, values)
                    except K.RowError as e:
                        ctx.problem(ref, str(e))
                        continue
                    except Exception as e:  # a database rule we didn't foresee: report it, carry on
                        ctx.problem(ref, f"Couldn't save this row ({e.__class__.__name__}). Check its values.")
                        continue
                    if status != "pending":
                        ctx.count(ref, status)
                        if kind.key in ctx.connections and status in ("new", "updated"):
                            ctx.connections[kind.key].append(_describe(kind.key, obj))
                if kind.finish:
                    with transaction.atomic():
                        kind.finish(ctx)
            if not commit or (strict and ctx.problem_total):
                raise _Rollback
            saved = True
    except _Rollback:
        pass
    report = _report(ctx, batch)
    report["saved"] = saved
    return report


def _describe(key, obj):
    if key == "smpp_logins":
        return {"account": str(obj.account), "what": f"SMPP login {obj.username}", "do": "connect to us"}
    if key == "connections":
        host = getattr(obj, "ip", None) or getattr(obj, "host", "")
        where = f"{host}:{obj.port}"
        return {"account": str(obj.account), "what": obj.title if where in obj.title else f"{obj.title} ({where})",
                "do": "allow our IP"}
    return {"account": str(obj.account), "what": obj.url, "do": "accept our calls"}


def _report(ctx, batch):
    kinds = []
    for k in K.KINDS:
        if k.key in ctx.counts:
            c = ctx.counts[k.key]
            kinds.append({"key": k.key, "label": k.sheet, **c})
    notes = list(ctx.notes)
    if ctx.allocated:
        notes.append(f"{ctx.allocated:,} numbers given to clients.")
    if ctx.made["customers"]:
        notes.append("Turned on outbound SMS sending for " + ", ".join(sorted(ctx.made["customers"])) +
                     " (no limits set: add any you want on their Outbound SMS tab).")
    if ctx.made["vendors"]:
        notes.append("Set up " + ", ".join(sorted(ctx.made["vendors"])) + " as outbound SMS clients (we can send to them).")
    unread = [s["name"] for s in batch.sheets if s.get("kind") not in K.BY_KEY]
    return {"kinds": kinds, "problems": ctx.problems, "problem_total": ctx.problem_total, "notes": notes,
            "unread": unread, "connections": ctx.connections,
            "good": sum(c["new"] + c["updated"] for c in ctx.counts.values()),
            "kept": sum(c["kept"] for c in ctx.counts.values()),
            "checked_at": timezone.now().isoformat()}


def import_now(batch, user):
    report = run(batch, user, commit=True)
    batch.report = report
    batch.status = batch.IMPORTED
    batch.imported_at = timezone.now()
    batch.sheets = [{**s, "rows": [], "row_numbers": []} for s in batch.sheets]  # rows can hold passwords: don't keep them
    batch.save()
    log(user, "import.run", batch.filename, rows=report["good"], problems=report["problem_total"])
    return report
