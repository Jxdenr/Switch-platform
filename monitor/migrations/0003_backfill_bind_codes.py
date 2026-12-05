"""Give existing refused-login rows the SMPP code we answered for that reason."""
from django.db import migrations

RULES = [("Wrong password", "smpp:0x0E"), ("login is disabled", "smpp:0x0F"),
         ("allowed IP list", "smpp:0x0D"), ("transmitter only", "smpp:0x0D")]


def forwards(apps, schema_editor):
    BindEvent = apps.get_model("monitor", "BindEvent")
    for needle, code in RULES:
        BindEvent.objects.filter(event="refused", kind="smpp_user", code="", reason__contains=needle).update(code=code)


class Migration(migrations.Migration):
    dependencies = [("monitor", "0002_status_codes")]
    operations = [migrations.RunPython(forwards, migrations.RunPython.noop)]
