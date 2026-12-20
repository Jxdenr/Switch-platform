from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("assistant", "0004_telegram_agent")]

    operations = [
        migrations.AddField(
            model_name="chatmessage",
            name="rating",
            field=models.SmallIntegerField(blank=True, help_text="1 helpful, -1 not helpful", null=True),
        ),
    ]
