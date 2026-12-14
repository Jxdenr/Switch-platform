"""Record what we answered the supplier for each SMS (submit_sm_resp / deliver_sm_resp / HTTP status).

Until now every SMS that reached the database was accepted: our SMPP server answered 0x00, Jasmin
answers 0x00 on its own, and the HTTP bind answered 200. So existing rows get exactly that."""
from django.db import migrations, models


def forwards(apps, schema_editor):
    Message = apps.get_model("sms", "Message")
    Message.objects.filter(supplier_code="", http_user__isnull=False).update(supplier_code="http:200")
    Message.objects.filter(supplier_code="", http_user__isnull=True).exclude(
        smpp_user__isnull=True, smsc__isnull=True).update(supplier_code="smpp:0x00")


class Migration(migrations.Migration):
    dependencies = [("sms", "0009_backfill_client_code")]
    operations = [
        migrations.AddField(
            model_name="message", name="supplier_code",
            field=models.CharField(blank=True, db_index=True, max_length=24,
                                   help_text="What we answered the supplier when it arrived, e.g. smpp:0x00 "
                                             "(accepted) or smpp:0x0B (number not ours). See core/codes.py")),
        migrations.RunPython(forwards, migrations.RunPython.noop),
    ]
