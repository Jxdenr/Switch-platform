from django.db import migrations, models
import crm.models


class Migration(migrations.Migration):
    dependencies = [("crm", "0027_termination_trunk_settings")]
    operations = [
        migrations.AddField("originationip", "strip_prefix", models.CharField(max_length=32, blank=True, default="", validators=[crm.models.validate_tech_prefix],
                                    help_text="Remove this exact prefix once if present. Use digits, #, * or +.")),
        migrations.AddField("originationip", "number_format", models.CharField(max_length=16, choices=[("international", "International"), ("national", "National")],
                                     default="international", blank=True,
                                     help_text="Use National when this Supplier sends local numbers. International keeps the existing format.")),
        migrations.AddField("originationip", "country", models.ForeignKey("core.Country", null=True, blank=True, on_delete=models.PROTECT,
                                help_text="Country for national numbers on this trunk. Also applies to caller matching in A-number mode.")),
    ]
