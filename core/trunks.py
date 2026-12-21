"""Client trunk names passed as plain FreeSWITCH channel variable values."""
import json
import re

from django import forms


def valid_trunk(name):
    return name == "" or (isinstance(name, str) and name.casefold() != "main" and name == name.strip()
                          and bool(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 ._-]{0,47}", name)))


def trunk_field():
    return forms.ChoiceField(required=False, help_text=(
        "Calls only. Try this Client’s addresses on the selected trunk in order. Blank means Main."))


def configure_trunks(form):
    """Only accept names on the submitted Client, even for a forged POST."""
    from crm.models import TerminationIp
    clients = form.fields["client"].queryset
    rows = TerminationIp.objects.filter(account__in=clients).order_by("trunk").values_list(
        "account_id", "trunk").distinct()
    names = {}
    for pk, name in rows:
        if valid_trunk(name):
            names.setdefault(str(pk), []).append(name)
    field = form.fields["trunk"]
    field.widget.attrs["data-trunks"] = json.dumps(names)
    selected = names.get(str(form["client"].value()), [""])
    field.choices = [(name, name or "Main") for name in selected]
