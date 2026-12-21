from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("voice", "0013_remove_client_billing_increment")]
    operations = [
        migrations.AddField(model_name="voiceentry", name="trunk", field=models.CharField(max_length=48, blank=True, default="")),
        migrations.AddField(model_name="call", name="trunk", field=models.CharField(max_length=48, blank=True, default="")),
    ]
