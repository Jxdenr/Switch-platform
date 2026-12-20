from django.core.validators import MinValueValidator
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("crm", "0029_termination_caller_id_format")]
    operations = [
        migrations.AddField("account", "voice_channels_in", models.PositiveIntegerField(
        "Max calls at once from this Supplier", null=True, blank=True,
        validators=[MinValueValidator(1)],
        help_text="Shared across all this Supplier’s trunks, including calls to our numbers and calls carried on. "
                  "Extra calls get SIP 503. Leave blank for no limit.")),
    ]
