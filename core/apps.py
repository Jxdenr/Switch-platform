from django.apps import AppConfig


class CoreConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "core"

    def ready(self):
        from . import checks, signals  # noqa: F401
        _help_on_every_widget()
        _no_dashes_in_dropdowns()


def _no_dashes_in_dropdowns():
    """Django's empty dropdown choice is "---------". Say "Choose..." instead, everywhere, unless a form
    already names its empty choice (e.g. "All countries")."""
    from django.db.models import fields
    from django.forms import models as form_models

    fields.BLANK_CHOICE_DASH[:] = [("", "Choose...")]
    original = form_models.ModelChoiceField.__init__

    def __init__(self, queryset, *, empty_label="---------", **kw):
        original(self, queryset, empty_label="Choose..." if empty_label == "---------" else empty_label, **kw)

    form_models.ModelChoiceField.__init__ = __init__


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
