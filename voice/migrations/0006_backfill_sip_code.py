"""Fill sip_code on existing calls from FreeSWITCH's protocol cause ("sip:503")."""
from django.db import migrations


def forwards(apps, schema_editor):
    Call = apps.get_model("voice", "Call")
    batch = []
    for c in Call.objects.filter(sip_code__isnull=True, proto_specific_cause__istartswith="sip:").only(
            "pk", "proto_specific_cause").iterator(chunk_size=2000):
        v = c.proto_specific_cause[4:].strip()
        if v.isdigit() and 100 <= int(v) <= 699:
            c.sip_code = int(v)
            batch.append(c)
        if len(batch) >= 1000:
            Call.objects.bulk_update(batch, ["sip_code"])
            batch = []
    if batch:
        Call.objects.bulk_update(batch, ["sip_code"])


class Migration(migrations.Migration):
    dependencies = [("voice", "0005_status_codes")]
    operations = [migrations.RunPython(forwards, migrations.RunPython.noop)]
