"""Fill client_code on existing SMS from what was already recorded. Only where the code is certain:
an HTTP forward that succeeded only says "2xx", so it stays blank."""
import re

from django.db import migrations

HTTP = re.compile(r"^HTTP (\d{3})\b")
SMPP = re.compile(r"SMPP error 0x([0-9A-Fa-f]+)")
TEXT = [("No deliver_sm_resp", "net:noresp"), ("disconnected before confirming", "net:disconnect"),
        ("no enabled HTTP endpoint or SMPP bind", "net:nobind"), ("Timeout", "net:timeout"),
        ("ConnectionError", "net:conn"), ("SSLError", "net:tls")]


def key_for(err):
    if m := HTTP.match(err):
        return f"http:{m.group(1)}"
    if m := SMPP.search(err):
        return f"smpp:0x{int(m.group(1), 16):02X}"
    for needle, key in TEXT:
        if needle in err:
            return key
    return ""


def forwards(apps, schema_editor):
    Message = apps.get_model("sms", "Message")
    # Delivered over a client's SMPP bind: their deliver_sm_resp was 0x00.
    Message.objects.filter(status="forwarded", client_bind__isnull=False, http_endpoint__isnull=True,
                           client_code="").update(client_code="smpp:0x00")
    batch = []
    for m in Message.objects.filter(status="failed", client_code="").exclude(last_error="").only(
            "pk", "last_error").iterator(chunk_size=2000):
        k = key_for(m.last_error)
        if k:
            m.client_code = k
            batch.append(m)
        if len(batch) >= 1000:
            Message.objects.bulk_update(batch, ["client_code"])
            batch = []
    if batch:
        Message.objects.bulk_update(batch, ["client_code"])


class Migration(migrations.Migration):
    dependencies = [("sms", "0008_status_codes")]
    operations = [migrations.RunPython(forwards, migrations.RunPython.noop)]
