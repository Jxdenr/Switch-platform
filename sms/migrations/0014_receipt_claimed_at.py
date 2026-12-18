from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("sms", "0013_long_sms_receipts")]

    operations = [
        migrations.AddField(
            model_name="message",
            name="receipt_claimed_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
    ]
