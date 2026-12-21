from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("voice", "0014_voice_trunks")]
    operations = [
        migrations.AddField(
            model_name="call",
            name="refused_by_us",
            field=models.BooleanField(null=True, blank=True, help_text="Whether our switch refused the call. Unknown on older records."),
        ),
    ]
