"""Load every mobile network (MCC-MNC) onto the shared network list, so rate cards keyed by MCC-MNC can
be read. Adds missing ones only: a name or prefixes the platform admin set are never touched. Run after
seed_lookups (it needs the countries). Safe to run more than once."""
import csv
from pathlib import Path

from django.core.management.base import BaseCommand

from core.models import Country
from wholesale.models import Network

DATA = Path(__file__).resolve().parents[2] / "data" / "mcc_mnc.csv"


def seed_networks():
    have = set(Network.objects.values_list("mcc", "mnc"))
    countries = {c.iso2.upper(): c for c in Country.objects.exclude(iso2="")}
    new = []
    with open(DATA, newline="") as f:
        for row in csv.DictReader(line for line in f if not line.startswith("#")):
            c = countries.get(row["iso2"])
            if c and (row["mcc"], row["mnc"]) not in have:
                have.add((row["mcc"], row["mnc"]))
                new.append(Network(country=c, name=row["name"], mcc=row["mcc"], mnc=row["mnc"]))
    Network.objects.bulk_create(new, batch_size=500)
    return len(new)


class Command(BaseCommand):
    help = "Add every mobile network (MCC-MNC) to the shared network list."

    def handle(self, *a, **o):
        n = seed_networks()
        if o.get("verbosity", 1):
            self.stdout.write(self.style.SUCCESS(f"{n} networks added."))
