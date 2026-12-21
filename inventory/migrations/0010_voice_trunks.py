from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("inventory", "0009_validate_connection_settings")]
    operations = [
        migrations.AddField(model_name="allocation", name="trunk", field=models.CharField(max_length=48, blank=True, default="")),
    ]
