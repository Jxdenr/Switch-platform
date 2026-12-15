from django.apps import AppConfig


class ReconcileConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "reconcile"
    verbose_name = "Bill checks"

    def ready(self):
        from . import help_text
        help_text.register()
