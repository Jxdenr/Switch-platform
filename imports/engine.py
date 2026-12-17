"""Check or run an import.

Both do exactly the same work inside one database transaction. A check then rolls everything
back, so what the check report says is what the import will do. Each row has its own savepoint,
so one bad row is reported and skipped without spoiling the rest.
"""
import re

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
        self.by_group = {}  # billing group pk -> what happened to it and to the numbers put in it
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

    def tally_group(self, group, status=None, numbers=None):
        """Remember a billing group, and count the numbers that went into it, for the report's breakdown."""
        t = self.by_group.get(group.pk)
        if t is None:  # built once per group, so a big import doesn't look the supplier up per number
            t = self.by_group[group.pk] = {
                "title": group.title, "supplier": str(group.supplier),
                "country": group.country.name if group.country_id else "",
                "status": None, "new": 0, "updated": 0, "kept": 0}
        if status:
            t["status"] = status
        if numbers:
            t[numbers] += 1

    def make_customer(self, acc):
        from wholesale.models import Customer
        if not Customer.objects.filter(account=acc).exists():
            Customer.objects.create(account=acc)
            self.made["customers"].add(acc.title)

    def make_vendor(self, acc):
        from wholesale.models import Vendor
        if not Vendor.objects.filter(account=acc).exists():
            Vendor.objects.create(account=acc)
            acc.make_route()
            self.made["vendors"].add(acc.title)


class _Rollback(Exception):
    pass


def ordered_sheets(batch):
    """Sheets in the order things depend on each other: companies first, numbers after groups."""
    order = {k.key: i for i, k in enumerate(K.KINDS)}
    return sorted([s for s in batch.sheets if s.get("kind") in K.BY_KEY], key=lambda s: order[s["kind"]])


def run(batch, user, commit=False):
    """Returns the report. With commit=False nothing is saved."""
    ctx = Context(batch, user)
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
            if not commit:
                raise _Rollback
    except _Rollback:
        pass
    return _report(ctx, batch)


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
    groups = sorted(ctx.by_group.values(), key=lambda g: (_natural(g["title"]), g["supplier"].casefold()))
    numbers = ctx.counts.get("numbers")
    if numbers and "billing_groups" in ctx.counts:
        for k in kinds:  # numbers live inside billing groups: say so, so the two lines read as one import
            if k["key"] == "numbers":
                k["label"] = "Numbers, inside those billing groups"
                k["nested"] = True
    notes = list(ctx.notes)
    if ctx.allocated:
        notes.append(f"{ctx.allocated:,} numbers given to clients.")
    if ctx.made["customers"]:
        notes.append("Turned on outbound SMS sending for " + ", ".join(sorted(ctx.made["customers"])) +
                     " (no limits set: add any you want on their Outbound SMS tab).")
    if ctx.made["vendors"]:
        notes.append("Made " + ", ".join(sorted(ctx.made["vendors"])) + " outbound SMS vendors.")
    unread = [s["name"] for s in batch.sheets if s.get("kind") not in K.BY_KEY]
    return {"kinds": kinds, "problems": ctx.problems, "problem_total": ctx.problem_total, "notes": notes,
            "unread": unread, "connections": ctx.connections,
            "groups": groups if any(g["new"] or g["updated"] or g["kept"] for g in groups) else [],
            "headline": _headline(groups),
            "good": sum(c["new"] + c["updated"] for c in ctx.counts.values()),
            "kept": sum(c["kept"] for c in ctx.counts.values()),
            "checked_at": timezone.now().isoformat()}


def _natural(text):
    """Sort "Range 2" before "Range 10"."""
    return [int(p) if p.isdigit() else p for p in re.split(r"(\d+)", text.casefold())]


def _plural(n, word):
    return f"{n:,} {word}{'' if n == 1 else 's'}"


def _headline(groups):
    """One plain sentence tying billing groups and their numbers together, e.g.
    "10 new billing groups, with 100 new numbers in them (10 in each)." Empty when no numbers are involved."""
    if not any(g["new"] or g["updated"] or g["kept"] for g in groups):
        return ""
    in_file = [g for g in groups if g["status"]]
    made = sum(1 for g in in_file if g["status"] == "new")
    filled = [g for g in groups if g["new"] or g["updated"]]
    added = sum(g["new"] for g in filled)
    updated = sum(g["updated"] for g in filled)
    kept = sum(g["kept"] for g in groups)
    moved = " and ".join(p for p in (added and _plural(added, "new number"),
                                     updated and _plural(updated, "updated number")) if p)
    each = {g["new"] + g["updated"] for g in filled}
    spread = f" ({next(iter(each)):,} in each)" if len(filled) > 1 and len(each) == 1 else ""
    if in_file:
        what = _plural(made, "new billing group") if made == len(in_file) else _plural(len(in_file), "billing group")
        if moved and {id(g) for g in filled} == {id(g) for g in in_file}:
            out = f"{what}, with {moved} in them{spread}."
        elif moved:
            out = f"{what}. {moved[0].upper() + moved[1:]} went into {_plural(len(filled), 'billing group')}{spread}."
        else:
            out = f"{what}."
    else:
        out = f"{moved[0].upper() + moved[1:]} put into {_plural(len(filled), 'billing group')} already in your portal{spread}." if moved else ""
    if kept:
        out += f" {_plural(kept, 'number')} {'was' if kept == 1 else 'were'} already in your portal and left as they were."
    return out.strip()


def import_now(batch, user):
    report = run(batch, user, commit=True)
    batch.report = report
    batch.status = batch.IMPORTED
    batch.imported_at = timezone.now()
    batch.sheets = [{**s, "rows": [], "row_numbers": []} for s in batch.sheets]  # rows can hold passwords: don't keep them
    batch.save()
    log(user, "import.run", batch.filename, rows=report["good"], problems=report["problem_total"])
    return report
