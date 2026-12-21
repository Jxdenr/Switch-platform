"""Client trunk names passed as plain FreeSWITCH channel variable values."""
import re

from django import forms


def valid_trunk(name):
    return name == "" or (isinstance(name, str) and name.casefold() != "main" and name == name.strip()
                          and bool(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 ._-]{0,47}", name)))


def trunk_field():
    return forms.ChoiceField(required=False, help_text=(
        "Calls only. Try this Client’s addresses on the selected trunk in order. Blank means Main."))


def trunk_names(clients):
    from crm.models import TerminationIp
    rows = TerminationIp.objects.filter(account__in=clients).order_by("trunk").values_list(
        "account_id", "trunk").distinct()
    names = {}
    for pk, name in rows:
        if valid_trunk(name):
            names.setdefault(str(pk), []).append(name)
    return names


def configure_trunks(form, names=None):
    """Only accept names on the submitted Client, even for a forged POST."""
    if names is None:
        names = trunk_names(form.fields["client"].queryset)
    form.trunk_names = names
    field = form.fields["trunk"]
    field.widget.attrs["data-trunks"] = "true"
    selected = names.get(str(form["client"].value()), [""])
    if "" not in selected and form.is_bound:
        if "blocked" in form.fields:
            field.required = not form["blocked"].value()
        else:
            field.required = form["use_for"].value() != "sms"
    field.choices = [(name, name or "Main") for name in selected]
