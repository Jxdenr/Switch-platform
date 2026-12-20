from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("voice", "0009_call_country"),
        ("crm", "0027_termination_trunk_settings"),
        ("wholesale", "0013_validate_connection_settings"),
    ]

    operations = [
        migrations.CreateModel(
            name="VoicePlan",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("tenant", models.ForeignKey("core.Tenant", editable=False, on_delete=models.PROTECT, related_name="+")),
                ("supplier", models.ForeignKey("crm.Account", on_delete=models.CASCADE, help_text="Apply only to calls this Supplier carries on.")),
                ("country", models.ForeignKey("core.Country", on_delete=models.CASCADE, help_text="Destination country for these calls.")),
                ("network", models.ForeignKey("wholesale.Network", null=True, blank=True, on_delete=models.CASCADE, help_text="Leave blank for all networks in the country.")),
                ("prefix", models.CharField(max_length=15, blank=True, help_text="Optional international prefix in digits, including the country code. The longest match wins.")),
                ("mode", models.CharField(max_length=8, default="lcr", choices=[("lcr", "Least cost"), ("priority", "Priority order"), ("split", "Split by percentage")], help_text="Choose the cheapest Client, a fixed order or a weighted first choice.")),
            ],
            options={"constraints": [models.UniqueConstraint(fields=["supplier", "country", "network", "prefix"], name="voice_destination_once"),
                       models.UniqueConstraint(fields=["supplier", "country", "prefix"], condition=models.Q(network__isnull=True), name="voice_country_once")]},
        ),
        migrations.CreateModel(
            name="VoiceEntry",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("tenant", models.ForeignKey("core.Tenant", editable=False, on_delete=models.PROTECT, related_name="+")),
                ("plan", models.ForeignKey("voice.VoicePlan", on_delete=models.CASCADE, related_name="entries")),
                ("client", models.ForeignKey("crm.Account", on_delete=models.CASCADE, help_text="Wholesale Client for this destination.")),
                ("priority", models.PositiveSmallIntegerField(default=1, help_text="Smaller numbers go first in priority order. Equal priorities use least cost.")),
                ("share", models.PositiveSmallIntegerField(default=0, help_text="First choice weight from 0 to 100. Zero means failover only when another eligible Client has a weight.")),
                ("blocked", models.BooleanField(default=False, help_text="Never send matching calls to this Client, even under a more specific plan.")),
            ],
            options={"constraints": [models.UniqueConstraint(fields=["plan", "client"], name="voice_client_once")]},
        ),
    ]
