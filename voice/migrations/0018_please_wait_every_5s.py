"""Please wait IVRs repeat after 5 seconds of quiet (Jaden, 22 Dec 2026), not 2.

Updates the ready-made "Please wait" menus that still have the old 2-second pause, and the hand-made
"Hold" menus from 21 Dec on live (no keys, only "No key pressed" = say it again). Menus someone changed
to another pause are left alone."""
from django.db import migrations


def forwards(apps, schema_editor):
    Ivr = apps.get_model("voice", "Ivr")
    Ivr.objects.filter(library_key__startswith="wait-", wait_seconds=2).update(wait_seconds=5)
    for m in Ivr.objects.filter(library_key="").exclude(wait_seconds=5):
        if not (m.title.startswith("Hold line") or m.title.startswith("Hold - ")):
            continue
        opts = list(m.options.values_list("key", "action"))
        if opts == [("none", "repeat")]:
            m.wait_seconds = 5
            m.save(update_fields=["wait_seconds"])


class Migration(migrations.Migration):
    dependencies = [("voice", "0017_invalid_number_test_calls")]
    operations = [migrations.RunPython(forwards, migrations.RunPython.noop)]
