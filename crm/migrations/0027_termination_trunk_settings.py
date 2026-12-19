import crm.models
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("crm", "0026_one_document_per_currency")]

    operations = [
        migrations.AddField(
            model_name="terminationip", name="tech_prefix",
            field=models.CharField(max_length=32, blank=True, default="", validators=[crm.models.validate_tech_prefix],
                help_text="Optional digits, #, * or + placed before the formatted number, for example 1234#."),
        ),
        migrations.AddField(
            model_name="terminationip", name="number_format",
            field=models.CharField(max_length=12, blank=True, default="",
                choices=[("", "International without +"), ("plus", "International with +"),
                         ("00", "International with 00"), ("national", "National")],
                help_text="How this Client expects numbers. National uses local dialling rules, such as a leading 0 in the UK."),
        ),
        migrations.AddField(
            model_name="terminationip", name="transport",
            field=models.CharField(max_length=3, blank=True, default="",
                choices=[("", "UDP (default)"), ("tcp", "TCP"), ("tls", "TLS")],
                help_text="How to send SIP signalling to this address. Choose the transport agreed with the Client."),
        ),
    ]
