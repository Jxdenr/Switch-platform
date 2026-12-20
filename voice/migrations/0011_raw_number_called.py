from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("voice", "0010_voice_plans")]
    operations = [
        migrations.AddField("call", "raw_number_called", models.TextField(blank=True, default="", help_text="Original dialled number before Supplier trunk formatting.")),
    ]
