from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("crm", "0032_remove_billing_increments")]
    operations = [
        migrations.AddField(model_name="terminationip", name="trunk", field=models.CharField(max_length=48, blank=True, default="")),
    ]
