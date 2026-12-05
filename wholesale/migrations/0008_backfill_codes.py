"""Fill the new code fields on existing outbound messages from what was already recorded.
The refusal codes follow the rules engine.accept() has always used for each reason."""
import re

from django.db import migrations

SMPP = re.compile(r"0x([0-9A-Fa-f]+)")
REFUSALS = [("Destination is not", 0x0B), ("Unknown country", 0x0B), ("blocked destination", 0x0B),
            ("No rate for", 0x0B), ("Sender ID", 0x0A), ("cap of", 0x58), ("spend cap", 0x58)]


def refusal_code(reason):
    for needle, code in REFUSALS:
        if needle in reason:
            return f"smpp:0x{code:02X}"
    return "smpp:0x45"


def forwards(apps, schema_editor):
    M = apps.get_model("wholesale", "OutboundMessage")
    M.objects.filter(answer_code="").exclude(status="refused").update(answer_code="smpp:0x00")
    # A vendor ID means the vendor accepted it (submit_sm_resp 0x00).
    M.objects.filter(vendor_code="").exclude(vendor_message_id="").update(vendor_code="smpp:0x00")
    batch = []
    qs = M.objects.filter(answer_code="", status="refused") | M.objects.filter(vendor_code="").exclude(tried=[])
    for m in qs.only("pk", "status", "reason", "tried", "answer_code", "vendor_code").iterator(chunk_size=2000):
        if m.status == "refused" and not m.answer_code:
            m.answer_code = refusal_code(m.reason or "")
        if not m.vendor_code and isinstance(m.tried, list) and m.tried:
            err = (m.tried[-1] or {}).get("error", "")
            if hit := SMPP.search(err):
                m.vendor_code = f"smpp:0x{int(hit.group(1), 16):02X}"
            elif "No answer" in err:
                m.vendor_code = "net:noresp"
        batch.append(m)
        if len(batch) >= 1000:
            M.objects.bulk_update(batch, ["answer_code", "vendor_code"])
            batch = []
    if batch:
        M.objects.bulk_update(batch, ["answer_code", "vendor_code"])


class Migration(migrations.Migration):
    dependencies = [("wholesale", "0007_status_codes")]
    operations = [migrations.RunPython(forwards, migrations.RunPython.noop)]
