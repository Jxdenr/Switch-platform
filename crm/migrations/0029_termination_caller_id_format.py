from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("crm", "0028_origin_number_format")]
    operations = [
        migrations.AddField("terminationip", "caller_id_format", models.CharField(max_length=12, blank=True, default="",
        choices=[("", "As received"), ("digits", "International digits"),
                 ("plus", "+ international"), ("national", "National")],
        help_text="How to present the caller ID on this address. Withheld and alphanumeric IDs stay unchanged.")),
    ]
