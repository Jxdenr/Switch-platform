import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("wholesale", "0015_ledger_request_token"),
    ]

    operations = [
        migrations.CreateModel(
            name="SendReplay",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("test_mode", models.BooleanField()),
                ("token", models.CharField(max_length=64)),
                ("fingerprint", models.CharField(max_length=64)),
                ("answer", models.TextField()),
                ("expires_at", models.DateTimeField(db_index=True)),
                ("account", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="+",
                                             to="crm.account")),
                ("tenant", models.ForeignKey(editable=False, on_delete=django.db.models.deletion.PROTECT,
                                            related_name="+", to="core.tenant")),
            ],
            options={
                "constraints": [models.UniqueConstraint(fields=("account", "test_mode", "token"),
                                                       name="wholesale_send_replay_account_token")],
            },
        ),
    ]
