"""Portal controls and read-only route previews for carried calls."""
from django import forms
from django.contrib import messages
from django.urls import reverse
from django.shortcuts import get_object_or_404, redirect, render

from core.access import require
from core.models import log
from core.params import as_id
from core.trunks import configure_trunks, trunk_field, trunk_names
from crm.models import Account
from .models import VoiceEntry, VoicePlan
from .onward import plan
from .routing import find_number


class PlanForm(forms.ModelForm):
    class Meta:
        model = VoicePlan
        fields = ["supplier", "country", "network", "prefix", "mode"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["supplier"].queryset = Account.objects.filter(is_supplier=True)

    def clean(self):
        data = super().clean()
        prefix = data.get("prefix")
        if prefix and not (prefix.isascii() and prefix.isdigit()):
            self.add_error("prefix", "Use digits only, including the country code.")
        if data.get("network") and data["network"].country != data.get("country"):
            self.add_error("network", "Choose a network in this country.")
        return data


class EntryForm(forms.ModelForm):
    trunk = trunk_field()

    class Meta:
        model = VoiceEntry
        fields = ["client", "trunk", "priority", "share", "blocked"]

    @staticmethod
    def clients():
        return Account.objects.filter(is_client=True, client_kind__in=Account.ROUTE_KINDS, voice_termination=True)

    def __init__(self, *args, names=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["client"].queryset = self.clients()
        configure_trunks(self, names)

    def clean_share(self):
        share = self.cleaned_data["share"]
        if share > 100:
            raise forms.ValidationError("Enter a weight from 0 to 100.")
        return share


class Preview(forms.Form):
    supplier = forms.ModelChoiceField(queryset=Account.objects.none(), help_text="Who sends the call to us?")
    dialled = forms.RegexField(r"^[0-9]{1,15}$", help_text="International number in digits, including country code.")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["supplier"].queryset = Account.objects.filter(is_supplier=True)


@require("voice", "money")
def voice_routes(request):
    action = request.POST.get("action")
    form = PlanForm(request.POST if action == "plan" else None)
    plans = list(VoicePlan.objects.select_related("supplier", "country", "network").prefetch_related(
        "entries__client").order_by("pk"))
    if action == "plan" and form.is_valid():
        row = form.save()
        log(request.user, "voice.plan.add", row, mode=row.mode)
        messages.success(request, "Voice plan added.")
        return redirect(reverse("ws_routes") + "?voice=1")
    if action in ("remove", "clear"):
        model = VoicePlan if action == "remove" else VoiceEntry
        row = get_object_or_404(model, pk=as_id(request.POST.get("id")))
        log(request.user, "voice.plan." + action, row, removed=str(row))
        row.delete()
        return redirect(reverse("ws_routes") + "?voice=1")
    names = trunk_names(EntryForm.clients()) if plans else {}
    for row in plans:
        editing = action == "entry" and request.POST.get("id") == str(row.pk)
        row.form = EntryForm(request.POST if editing else None, names=names, auto_id=f"entry_{row.pk}_%s")
        if editing and row.form.is_valid():
            values = row.form.cleaned_data.copy()
            client = values.pop("client")
            VoiceEntry.objects.update_or_create(plan=row, client=client, defaults=values)
            log(request.user, "voice.plan.entry", row, client=str(client), **values)
            messages.success(request, "Client preferences saved.")
            return redirect(reverse("ws_routes") + "?voice=1")
    preview = Preview(request.GET if "dialled" in request.GET else None, auto_id="preview_%s")
    result = None
    reason = ""
    if preview.is_valid():
        supplier = preview.cleaned_data["supplier"]
        number = preview.cleaned_data["dialled"]
        own = find_number(number, tenant_id=supplier.tenant_id)
        if own:
            from inventory.models import Allocation
            allocation = Allocation.objects.filter(number=own, channel="voice", ends_at__isnull=True).first()
            reason = "One of our numbers. Only the allocated Client can receive this call."
            if allocation:
                name = allocation.trunk or "Main"
                reason += f" Trunk: {name}."
                if not allocation.client.termination_ips.filter(trunk=allocation.trunk).exists():
                    reason += " No termination IP on this trunk."
        elif not supplier.voice_onward:
            reason = "This Supplier has carry-on switched off."
        else:
            result = plan(supplier, number)
    return render(request, "voice/plans.html", dict(plans=plans, trunk_names=names, plan_form=form, preview=preview,
                                                   result=result, reason=reason))
