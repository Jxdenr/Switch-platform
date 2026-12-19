from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("sms", "0014_receipt_claimed_at")]

    operations = [
        migrations.AddField(
            model_name="message",
            name="jasmin_replay_key",
            field=models.CharField(blank=True, editable=False, max_length=64, null=True),
        ),
        migrations.AddConstraint(
            model_name="message",
            constraint=models.UniqueConstraint(
                fields=("tenant", "jasmin_replay_key"),
                condition=models.Q(jasmin_replay_key__isnull=False),
                name="sms_jasmin_replay_unique",
            ),
        ),
    ]
