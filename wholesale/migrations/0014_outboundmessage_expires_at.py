from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("wholesale", "0013_validate_connection_settings")]

    operations = [
        migrations.AddField(
            model_name="outboundmessage",
            name="expires_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
    ]
