from django.apps import AppConfig


class CoreConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "core"

    def ready(self):
        from . import signals  # noqa: F401
        _help_on_every_widget()


def _help_on_every_widget():
    """Put each form field's help text on its input as data-help.

    Some templates lay fields out by hand and don't print help_text. static/js/guide.js reads data-help and
    adds an (i) next to the field's label wherever no help line is showing, so every field is explained
    whichever template draws it.
    """
    from django.forms.boundfield import BoundField

    original = BoundField.build_widget_attrs

    def build_widget_attrs(self, attrs, widget=None):
        attrs = original(self, attrs, widget)
        if self.help_text and "data-help" not in attrs:
            attrs["data-help"] = str(self.help_text)
        return attrs

    BoundField.build_widget_attrs = build_widget_attrs
