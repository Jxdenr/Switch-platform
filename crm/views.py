from datetime import timedelta

from django import forms
from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Count, Q
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from core.access import can, client_account, portal_view, require, require_any
from core.audit import form_changes, is_secret, plain
from core.models import log
from core.smpp import PASSWORD_MAX, SYSTEM_TYPE_MAX, USERNAME_MAX
from sms.views import _date_range
from wholesale.models import ApiKey as WKey, BuyRate, SellRate, VendorBind as VBind
from monitor.models import BindEvent

from . import models as m
from . import statements as st


class FoldMixin:
    """Forms list rarely needed fields in `advanced_fields`; partials/form.html folds them under "More options"."""
    advanced_fields = []

    def advanced_bound(self):
        return [b for b in self.visible_fields() if b.name in self.advanced_fields]

    def basic_bound(self):
        return [b for b in self.visible_fields() if b.name not in self.advanced_fields]

    # Optional: split the form into titled sections, e.g. [("Login", "The System ID they gave us.", ["username"])].
    # partials/form.html then shows one numbered card per section. Fields left out go in the last section.
    sections = []

    def section_groups(self):
        if not self.sections:
            return []
        bound = {b.name: b for b in self.visible_fields()}
        used, out = set(), []
        for title, note, names in self.sections:
            fields = [bound[n] for n in names if n in bound]
            used.update(b.name for b in fields)
            if fields:
                out.append({"title": title, "note": note, "fields": fields})
        rest = [b for n, b in bound.items() if n not in used]
        if not out:
            return []
        out[-1]["fields"] += rest
        for sec in out:
            sec["more"] = [b for b in sec["fields"] if b.name in self.advanced_fields]
            sec["fields"] = [b for b in sec["fields"] if b.name not in self.advanced_fields]
            sec["more_open"] = any(b.errors or self._changed_from_default(b) for b in sec["more"])
        return out

    def advanced_open(self):
        """Unfold when an advanced field has an error or a non-default value, so nothing is hidden by surprise."""
        return any(b.errors or self._changed_from_default(b) for b in self.advanced_bound())

    def _changed_from_default(self, b):
        try:
            value = b.field.clean(b.value())
        except forms.ValidationError:
            return True
        try:
            default = self._meta.model._meta.get_field(b.name).get_default()
        except Exception:
            default = None
        if hasattr(value, "pk"):
            value = value.pk
        return value not in (None, "") and value != default and not (value is False and default in (None, ""))


class AccountForm(FoldMixin, forms.ModelForm):
    class Meta:
        model = m.Account
        fields = ["title", "is_supplier", "is_client", "client_kind", "currency", "payment_terms", "account_manager",
                  "billing_email", "auto_statements", "billing_time_zone", "vat_rate", "tags", "active", "notes",
                  "send_back_smpp", "send_back_smpp_custom", "send_back_http", "send_back_sip",
                  "send_back_undeliverable", "record_sent_back", "send_receipts", "sms_onward", "voice_onward", "voice_allow_loss",
                  "voice_invalid_ivr", "voice_invalid_max_seconds", "voice_cps", "voice_channels_in", "voice_termination", "voice_channels"]
        labels = {"is_supplier": "Supplier", "is_client": "Client", "account_manager": "Account manager",
                  "auto_statements": "Email statements / invoices automatically"}
        help_texts = {
            "title": "The company name, as it appears on invoices and statements.",
            "is_supplier": "Tick if they send us traffic on numbers they own, and we invoice them for it.",
            "is_client": "Tick if we pass traffic on to them and pay them for it. An account can be both.",
            "currency": "The currency their rates, invoices and statements are in.",
            "payment_terms": "How often they're invoiced (weekly or monthly) and how many days they have to "
                             "pay, e.g. 30/45 = a monthly invoice, due 45 days after the month ends.",
            "auto_statements": "Email each invoice (suppliers) or statement (clients) to the billing email as "
                               "soon as its week or month ends.",
            "tags": "Optional labels for your own use, e.g. \"UK, priority\". Shown in the list and searchable.",
            "active": "Untick to pause the account: statements and invoices stop and its outbound SMS is refused. "
                      "Nothing is deleted.",
            "notes": "Private notes for your team. Customers never see these.",
        }
        widgets = {"notes": forms.Textarea(attrs={"rows": 3})}

    # Shown folded away under "More options" so the everyday form stays short.
    advanced_fields = ["account_manager", "billing_time_zone", "vat_rate", "tags"]
    # How we refuse a supplier's traffic for numbers that aren't ours. Only shown for suppliers.
    send_back_fields = ["sms_onward", "send_back_smpp", "send_back_smpp_custom", "send_back_http", "send_back_sip",
                        "send_back_undeliverable", "record_sent_back", "send_receipts"]
    sections = [
        ("The account", "Who they are, and how they're billed.",
         ["title", "is_supplier", "is_client", "client_kind", "currency", "payment_terms", "billing_email", "auto_statements",
          "active", "notes", "account_manager", "billing_time_zone", "vat_rate", "tags"]),
        ("Numbers that aren't ours", "Suppliers only. Some suppliers send us all their traffic for a country and "
         "expect us to take only our numbers. We send the rest back straight away with the code below, so they "
         "can try their next route. Ask them which code makes their system do that.", send_back_fields[:-1]),
        ("Delivery receipts", "Suppliers only. Whether we tell them what happened to each SMS they asked about.",
         ["send_receipts"]),
        ("Calls to any number", "Optional, all off unless set. Suppliers: carry their calls for numbers that "
         "aren't ours on to Clients (cheapest first, the next one if a Client fails) instead of sending them "
         "back, and cap how fast they send. Clients: take those calls, and cap how many at once.",
         ["voice_onward", "voice_allow_loss", "voice_invalid_ivr", "voice_invalid_max_seconds", "voice_cps", "voice_channels_in", "voice_termination",
          "voice_channels"]),
    ]
    supplier_voice_fields = ["voice_onward", "voice_allow_loss", "voice_invalid_ivr", "voice_invalid_max_seconds", "voice_cps", "voice_channels_in"]
    client_voice_fields = ["voice_termination", "voice_channels"]

    def clean_billing_time_zone(self):
        # Left out of a post: keep what the account has, UTC for a new one.
        return self.cleaned_data.get("billing_time_zone") or self.instance.billing_time_zone or "UTC"

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        for name in ("send_back_undeliverable", "sms_onward", "voice_onward"):
            if name in self.fields:
                self.fields[name].help_text = self.fields[name].help_text.replace("code above", "code below")
        if not self.instance.pk and not self.initial.get("currency"):
            from core.models import portal_default_currency
            self.initial["currency"] = portal_default_currency()  # long list: start on the usual one
        from core.timezones import choices as tz_choices
        f = self.fields["billing_time_zone"]
        self.fields["billing_time_zone"] = forms.ChoiceField(choices=tz_choices(), label=f.label, required=False,
                                                             help_text=f.help_text, initial="UTC")
        if not (self.instance.is_supplier or self.initial.get("is_supplier") or self.data.get("is_supplier")):
            for name in self.send_back_fields:  # a client-only account: nothing to send back
                del self.fields[name]
            for name in self.supplier_voice_fields:
                del self.fields[name]
        elif self.instance.pk:
            from voice.routing import supplier_calls
            count = supplier_calls(self.instance.pk).count()
            field = self.fields["voice_channels_in"]
            if self.instance.voice_channels_in:
                field.label += f" ({count} active now)"
            else:
                field.label += f" ({count} tracked now)"
                field.help_text += " Calls to our numbers without any limits are untracked until a limit is set."
        if not (self.instance.is_client or self.initial.get("is_client") or self.data.get("is_client")):
            for name in self.client_voice_fields + ["client_kind"]:
                del self.fields[name]
        else:
            self.fields["client_kind"].required = False  # left out of a post: keep what the account has
        for name in self.send_back_fields + self.supplier_voice_fields + self.client_voice_fields:
            if name in self.fields:
                self.fields[name].required = False  # left out of a post: keep what the account has

        team = portal_team()
        if team.count() <= 1:
            # A one-person portal has nobody to hand an account to, so the question is pointless.
            del self.fields["account_manager"]
            return
        f = self.fields["account_manager"]
        f.queryset = team  # only this portal's own team can manage an account
        f.required = False
        f.empty_label = "None"
        f.help_text = "Optional. The team member who looks after this account."

    def clean(self):
        data = super().clean()
        for name in self.supplier_voice_fields + self.client_voice_fields:
            # Left out of a post (e.g. the short form on another tab): keep what the account has.
            if name in self.fields and name not in self.data and not isinstance(self.fields[name], forms.BooleanField):
                data[name] = getattr(self.instance, name)
        for name in self.send_back_fields:
            if name in self.fields and name not in self.data and not isinstance(self.fields[name], forms.BooleanField):
                data[name] = getattr(self.instance, name)
            elif name in self.fields and data.get(name) in (None, "") and name != "send_back_smpp_custom":
                data[name] = getattr(self.instance, name)
        if "client_kind" in self.fields and not data.get("client_kind"):
            data["client_kind"] = self.instance.client_kind or m.Account.NUMBERS
        if data.get("voice_termination") and data.get("client_kind") == m.Account.NUMBERS:
            self.add_error("voice_termination", "A numbers Client only gets calls to the numbers we give them. "
                           "Set \"What this Client is for\" to Wholesale route or Both first.")
        if data.get("send_back_smpp") == "custom" and not data.get("send_back_smpp_custom"):
            self.add_error("send_back_smpp_custom", "Type the code to send back, e.g. 0x45, or pick one from the list.")
        return data


def portal_team():
    """Active owner and team logins of the current portal (client logins excluded)."""
    from django.contrib.auth import get_user_model
    from core.tenancy import current_id
    return get_user_model().objects.filter(
        profile__tenant_id=current_id(), profile__role__in=["owner", "member"], is_active=True)


# Every panel on the account page. kind -> (model, fields, singular label, group)
PANELS = {
    "smpp-user": (m.SmppUser, ["title", "role", "username", "password", "ip", "system_type", "enabled"], "SMPP user (binds to us)", "sms"),
    "http-user": (m.HttpUser, ["title", "api_key", "ip", "enabled"], "HTTP user (supplier sends SMS to us over HTTP)",
                  "sms"),
    "smsc": (m.Smsc, ["title", "ip", "port", "username", "password", "system_type", "transceiver",
                      "src_ton", "dst_ton", "enabled"], "SMSC (we bind to carrier)", "sms"),
    "client-smsc": (m.ClientSmsc, ["title", "host", "port", "username", "password", "system_type", "transceiver", "tps",
                                   "enabled"], "Client SMSC (we bind to the client's server and send them SMS)", "sms"),
    "http-endpoint": (m.HttpEndpoint, ["title", "url", "method", "to_param", "from_param", "message_param",
                                       "uuid_param", "enabled"], "HTTP endpoint (we push SMS to client)", "sms"),
    "wholesale-key": (WKey, ["title", "key", "ip", "dlr_url", "reply_url", "tps", "test_mode", "test_delivered_pct",
                             "test_price", "enabled"], "Wholesale HTTP key (supplier sends traffic over HTTP)",
                      "wholesale"),
    "vendor-bind": (VBind, ["title", "host", "port", "username", "password", "system_type", "bind_mode", "tps",
                            "window", "src_ton", "src_npi", "enabled"], "Client bind (we bind to the client)",
                    "wholesale"),
    "sell-rate": (SellRate, ["country", "network", "rate"], "Sell rate (supplier pays us)", "wholesale"),
    "buy-rate": (BuyRate, ["country", "network", "rate"], "Buy rate (we pay the client)", "wholesale"),
    "prefix": (m.Prefix, ["prefix"], "Supplier prefix", "sms"),
    "notification": (m.Notification, ["url"], "Notification URL", "sms"),
    "origination-ip": (m.OriginationIp, ["title", "ip", "ip_type", "strip_prefix", "number_format", "country"], "Origination IP", "voice"),
    "termination-ip": (m.TerminationIp, ["title", "ip", "trunk", "priority", "tech_prefix", "number_format", "caller_id_format", "transport"], "Termination IP", "voice"),
    "contact": (m.Contact, ["title", "first_name", "surname", "email", "telephone", "skype", "telegram", "whatsapp"],
                "Contact", "details"),
    "address": (m.Address, ["title", "address1", "address2", "address3", "postcode", "country"], "Address", "details"),
    "bank": (m.BankAccount, ["title", "bank_name", "account_name", "iban", "swift", "account_number", "sort_code",
                             "currency"], "Bank account", "details"),
}
SECRET_FIELDS = {"password"}
SMPP_LOGIN_PANELS = {"smpp-user", "smsc", "vendor-bind", "client-smsc"}
# How each panel looks on the account page: short title, one-line note, direction.
# "in" = they connect to us, "out" = we connect to them, "set" = a setting, "" = plain.
PANEL_LOOK = {
    "smpp-user": ("SMPP user", "They bind to our server", "in"),
    "http-user": ("HTTP user", "They send us SMS over HTTP", "in"),
    "smsc": ("SMSC", "We bind to their server", "out"),
    "client-smsc": ("Client SMSC", "We bind to them and send their SMS", "out"),
    "http-endpoint": ("HTTP endpoint", "We post SMS to their URL", "out"),
    "prefix": ("Supplier prefix", "", "set"),
    "notification": ("Notification URL", "", "set"),
    "origination-ip": ("Origination IP", "Calls come to us from here", "in"),
    "termination-ip": ("Termination IP", "We send calls to here", "out"),
}


# SMPP number formats, in words. Blank ("Automatic") leaves the choice to the system.
TON_CHOICES = [("", "Automatic (recommended)"), (0, "Unknown (0)"), (1, "International, e.g. 447700900123 (1)"),
               (2, "National, e.g. 07700900123 (2)"), (3, "Network specific (3)"), (4, "Subscriber number (4)"),
               (5, "Sender name, e.g. MYBRAND (5)"), (6, "Short code (6)")]
NPI_CHOICES = [("", "Automatic (recommended)"), (0, "Unknown (0)"), (1, "Phone number, E.164 (1)"),
               (8, "National (8)"), (9, "Private (9)")]

# Plain-English labels and one-line help for the connection forms, plus the fields folded under "More options".
_IP = ("Optional. Only accept connections from these IP addresses, comma separated. A range like "
       "203.0.113.0/24 works too. Leave blank to allow any.")
_SYSTYPE = ("Leave blank unless they gave you one. Some servers ask for a short code here, e.g. \"SMPP\". "
            "12 characters at most.")
_PW_THEIRS = ("The password they gave you. SMPP allows 8 characters at most: a longer one gets cut short "
              "and the login fails, so ask them for a shorter one.")
_PW_OURS = ("The password they log in with. SMPP allows 8 characters at most: their software cuts longer "
            "ones short and the login fails.")
PANEL_TEXT = {
    "smpp-user": {
        "labels": {"title": "Name", "role": "What this login is for", "username": "Username (System ID)",
                   "ip": "Allowed IP addresses", "system_type": "System type",
                   "enabled": "Enabled"},
        "help": {"title": "Your own label, e.g. \"Acme main bind\".",
                 "role": "Whether they send us messages, receive messages from us, or both via wholesale.",
                 "username": "The username they log in to our SMPP server with. 15 characters at most.",
                 "password": _PW_OURS,
                 "ip": _IP, "system_type": _SYSTYPE,
                 "enabled": "Untick to block this login without deleting it."},
        "advanced": ["ip", "system_type"],
    },
    "http-user": {
        "labels": {"title": "Name", "api_key": "API key", "ip": "Allowed IP addresses"},
        "help": {"title": "Your own label, e.g. \"Acme HTTP\".",
                 "api_key": "Made for you. Give it to the supplier: they send it with every message.",
                 "ip": _IP, "enabled": "Untick to block this key without deleting it."},
        "advanced": ["ip"],
    },
    "smsc": {
        "labels": {"title": "Name", "ip": "Their server address", "port": "Port",
                   "username": "Username (System ID)", "system_type": "System type",
                   "transceiver": "Send and receive on one connection (transceiver)",
                   "src_ton": "Sender number type (TON)", "dst_ton": "Recipient number type (TON)",
                   "enabled": "Enabled"},
        "help": {"title": "Your own label, e.g. \"Acme SMSC\".",
                 "ip": "The IP address or host name they gave you.",
                 "port": "Usually 2775. Use the port they gave you.",
                 "username": "The username they gave you for their server. SMPP allows 15 characters at most.",
                 "password": _PW_THEIRS,
                 "system_type": _SYSTYPE,
                 "transceiver": "Leave ticked. Untick only if they say they need a receive-only connection.",
                 "src_ton": "Type of number the sender is, e.g. a phone number or a brand name. Leave on Automatic unless they ask.",
                 "dst_ton": "Type of number we send to, e.g. international. Leave on Automatic unless they ask.",
                 "enabled": "Untick to disconnect from them without deleting the settings."},
        "advanced": ["src_ton", "dst_ton"],
        "ton": ["src_ton", "dst_ton"],
    },
    "client-smsc": {
        "labels": {"title": "Name", "host": "Their server address", "port": "Port",
                   "username": "Username (System ID)", "system_type": "System type",
                   "transceiver": "Send and receive on one connection (transceiver)",
                   "tps": "Messages per second", "enabled": "Enabled"},
        "help": {"title": "Your own label, e.g. \"Acme server\".",
                 "host": "The IP address or host name of the client's SMPP server. Use this only for clients "
                         "whose platform wants us to bind to them: their SMS then go this way, not over "
                         "their bind to us.",
                 "port": "Usually 2775. Use the port they gave you.",
                 "username": "The username they gave you for their server. SMPP allows 15 characters at most.",
                 "password": _PW_THEIRS,
                 "system_type": _SYSTYPE,
                 "transceiver": "Leave ticked. Untick only if they say they need a send-only (transmitter) connection.",
                 "tps": "The most messages per second we send them. Use the figure they gave you.",
                 "enabled": "Untick to disconnect from them without deleting the settings. Their SMS then go "
                            "over their own bind to us again."},
        "advanced": ["system_type", "transceiver"],
    },
    "http-endpoint": {
        "labels": {"title": "Name", "url": "Their web address (URL)", "method": "Send as",
                   "to_param": "Name for the recipient", "from_param": "Name for the sender",
                   "message_param": "Name for the message text", "uuid_param": "Name for the message ID"},
        "help": {"title": "Your own label, e.g. \"Acme webhook\".",
                 "url": "Where we deliver each message, e.g. https://example.com/sms.",
                 "method": "POST suits almost everyone. Use GET only if they ask.",
                 "to_param": "Only change if their system expects a different name. Default: to.",
                 "from_param": "Only change if their system expects a different name. Default: from.",
                 "message_param": "Only change if their system expects a different name. Default: message.",
                 "uuid_param": "Only change if their system expects a different name. Default: uuid.",
                 "enabled": "Untick to stop sending to them without deleting the settings."},
        "advanced": ["method", "to_param", "from_param", "message_param", "uuid_param"],
    },
    "wholesale-key": {
        "labels": {"title": "Name", "key": "API key", "ip": "Allowed IP addresses",
                   "dlr_url": "Delivery receipt URL", "reply_url": "Replies URL"},
        "help": {"title": "Your own label, e.g. \"Acme HTTP\".",
                 "key": "Made for you. Give it to the supplier: they send it with every message.",
                 "ip": _IP,
                 "dlr_url": "Optional. Where we send delivery receipts. Leave blank if they don't want them.",
                 "reply_url": "Optional. Where we send texts people reply to their messages with (two-way SMS). "
                              "We POST from, to, text, received_at and reply_to_id. Blank = replies aren't passed on.",
                 "tps": "The most messages per second they may send. Extra messages are refused.",
                 "test_mode": "Tick for a test login: nothing is sent to any network.",
                 "test_delivered_pct": "Test logins only: the share of simulated receipts that say delivered.",
                 "test_price": "Test logins only: what each test message costs them. 0 = free.",
                 "enabled": "Untick to block this key without deleting it."},
        "advanced": ["ip", "test_mode", "test_delivered_pct", "test_price"],
    },
    "vendor-bind": {
        "labels": {"title": "Name", "host": "Their server address", "port": "Port",
                   "username": "Username (System ID)", "system_type": "System type",
                   "bind_mode": "Connection type", "window": "Messages in flight",
                   "src_ton": "Sender number type (TON)", "src_npi": "Sender number plan (NPI)",
                   "enabled": "Enabled"},
        "help": {"title": "Your own label, e.g. \"Client A UK\".",
                 "host": "The IP address or host name they gave you.",
                 "port": "Usually 2775. Use the port they gave you.",
                 "username": "The username they gave you for their server. SMPP allows 15 characters at most.",
                 "password": _PW_THEIRS,
                 "system_type": _SYSTYPE,
                 "bind_mode": "Leave on one connection unless they ask for two.",
                 "tps": "The most messages per second they allow. Use the figure in their offer.",
                 "window": "How many messages we send before waiting for replies. 10 suits most clients.",
                 "src_ton": "Type of number the sender is. Automatic picks it from each sender. Change only if asked.",
                 "src_npi": "Goes with the sender format. Leave on Automatic unless they ask for a value.",
                 "enabled": "Untick to stop sending to them without deleting the settings."},
        "advanced": ["window", "src_ton", "src_npi"],
        "ton": ["src_ton"], "npi": ["src_npi"],
    },
}


# The account page's other panels: contacts, bank details, voice IPs, outbound rates.
PANEL_TEXT.update({
    "sell-rate": {
        "labels": {"rate": "Price per message"},
        "help": {"country": "The destination country this price is for.",
                 "network": "Optional. Pick a network to price it differently from the rest of the country.",
                 "rate": "What this supplier pays us for each message, in their currency."},
    },
    "buy-rate": {
        "labels": {"rate": "Cost per message"},
        "help": {"country": "The destination country this cost is for.",
                 "network": "Optional. Pick a network if the client charges it differently.",
                 "rate": "What this client charges us for each message, in their currency."},
    },
    "prefix": {
        "labels": {"prefix": "Number prefix"},
        "help": {"prefix": "Optional. The start of this supplier's numbers, e.g. 447700. Digits only. When set, "
                           "adding numbers to their billing groups checks every number starts with one of these."},
    },
    "notification": {
        "labels": {"url": "Notification URL"},
        "help": {"url": "Optional. A web address of theirs, e.g. https://example.com/hook. We send it a short "
                        "message (JSON) when one of their binds connects or drops, when a limit you set stops "
                        "their traffic, or when their balance drops below the warning level."},
    },
    "origination-ip": {
        "labels": {"title": "Name", "ip": "IP address", "ip_type": "Match calls by",
                   "strip_prefix": "Prefix to remove", "number_format": "Incoming number format",
                   "country": "Country for local numbers"},
        "help": {"title": "Your own label, e.g. \"Acme SBC 1\".",
                 "ip": "An address their calls come to us from, e.g. 203.0.113.10. They send calls to our "
                       "server's IP on SIP port 5060. Once a supplier has any, calls from other addresses "
                       "are refused (SIP 403). None = calls from any address.",
                 "ip_type": "How we find which of our numbers a call from this address is for: by the number "
                            "dialled (usual), or by the caller's number for routes where our numbers show as "
                            "the caller.",
                 "strip_prefix": "Remove this exact prefix once from incoming numbers, if present.",
                 "number_format": "Choose National for local numbers without the country code.",
                 "country": "Country used to interpret local numbers on this Supplier trunk."},
        "choices": {"ip_type": [("B", "Number dialled"), ("A", "Caller's number")]},
    },
    "termination-ip": {
        "labels": {"title": "Name", "ip": "IP address or host", "priority": "Order",
                   "tech_prefix": "Prefix to send", "number_format": "Number format",
                   "caller_id_format": "Caller ID format", "transport": "Signalling transport"},
        "help": {"title": "Your own label, e.g. \"Acme SBC 1\".",
                 "ip": "Where we send their calls, e.g. 203.0.113.20 or sip.example.com. Add :port if it isn't "
                       "5060, e.g. 203.0.113.20:5080. They must accept calls from our server's IP.",
                 "trunk": "Leave blank for Main. Give backup addresses the same name. Use letters, digits, spaces, dots, hyphens or underscores.",
                 "priority": "Within this trunk, 1 is tried first, then 2 if it fails.",
                 "tech_prefix": "Optional prefix sent before the formatted number, e.g. 1234#.",
                 "number_format": "How this Client expects the dialled number, with or without a country code.",
                 "caller_id_format": "How to present the caller ID to this Client. Withheld IDs stay unchanged.",
                 "transport": "How to send call setup messages to this address. Use the transport agreed with the Client."},
    },
    "contact": {
        "labels": {"surname": "Last name"},
        "help": {"title": "Optional, e.g. Ms.", "first_name": "Their first name.", "surname": "Optional.",
                 "email": "Work email. Not used for statements: set Billing email on the account for that.",
                 "telephone": "With country code, e.g. +44 20 7946 0000.", "skype": "Optional. Their Skype name.",
                 "telegram": "Optional. Their Telegram username.", "whatsapp": "Optional. Their WhatsApp number."},
    },
    "address": {
        "labels": {"title": "Name", "address1": "Address line 1", "address2": "Address line 2",
                   "address3": "Address line 3"},
        "help": {"title": "Your own label, e.g. \"Head office\" or \"Billing\".",
                 "address1": "Building and street.", "address2": "Optional, e.g. town.",
                 "address3": "Optional, e.g. county or state.", "postcode": "Postcode or ZIP.",
                 "country": "Optional."},
    },
    "bank": {
        "labels": {"title": "Name", "iban": "IBAN", "swift": "SWIFT / BIC"},
        "help": {"title": "Your own label, e.g. \"GBP account\".", "bank_name": "The bank, e.g. Barclays.",
                 "account_name": "The name the account is held in.",
                 "iban": "International account number, e.g. GB29 NWBK 6016 1331 9268 19. Needed for most foreign payments.",
                 "swift": "The bank's 8 or 11 character code, e.g. NWBKGB2L.",
                 "account_number": "Local account number. UK: 8 digits.", "sort_code": "UK only, e.g. 60-16-13.",
                 "currency": "The currency this account is in."},
    },
})


# Each connection form in titled sections (partials/form.html shows one numbered card per section).
_ABOUT = ("About", "Your own name for this connection, so you can find it later.", ["title", "enabled"])
_THEIR_SERVER = ("Their server", "Where we connect to. They send you this when they set up the route.")
_THEIR_LOGIN = ("Login", "The System ID and password they created for us.", ["username", "password", "system_type"])
_LINK = ("Connection", "How the link behaves. The defaults suit almost everyone.")
PANEL_SECTIONS = {
    "smpp-user": [_ABOUT,
                  ("Login", "What they type into their SMPP software to log in to our server.",
                   ["role", "username", "password"]),
                  ("Security", "Optional. Lock the login to their addresses.", ["ip", "system_type"])],
    "http-user": [_ABOUT, ("Key", "What they send with every message.", ["api_key", "ip"])],
    "smsc": [_ABOUT, (*_THEIR_SERVER, ["ip", "port"]), _THEIR_LOGIN,
             (*_LINK, ["transceiver", "src_ton", "dst_ton"])],
    "client-smsc": [_ABOUT, (*_THEIR_SERVER, ["host", "port"]), ("Login", _THEIR_LOGIN[1], ["username", "password"]),
                    (*_LINK, ["tps", "system_type", "transceiver"])],
    "http-endpoint": [_ABOUT, ("Their web address", "Where we deliver each message.", ["url"]),
                      ("Field names", "Only change these if their system expects different names.",
                       ["method", "to_param", "from_param", "message_param", "uuid_param"])],
    "wholesale-key": [_ABOUT, ("Key", "What they send with every message.", ["key", "tps", "ip"]),
                      ("Where we send replies", "Optional web addresses of theirs.", ["dlr_url", "reply_url"]),
                      ("Test login", "Optional. A login that sends nothing to any network.",
                       ["test_mode", "test_delivered_pct", "test_price"])],
    "vendor-bind": [_ABOUT, (*_THEIR_SERVER, ["host", "port"]), _THEIR_LOGIN,
                    (*_LINK, ["bind_mode", "tps", "window", "src_ton", "src_npi"])],
    "contact": [("Who", "The person you deal with.", ["title", "first_name", "surname"]),
                ("How to reach them", "Fill in the ones they use.",
                 ["email", "telephone", "skype", "telegram", "whatsapp"])],
    "bank": [("About", "Your own name for this account.", ["title", "currency"]),
             ("Bank details", "As printed on their invoice or bank letter.",
              ["bank_name", "account_name", "iban", "swift", "account_number", "sort_code"])],
}
for _k, _s in PANEL_SECTIONS.items():
    PANEL_TEXT.setdefault(_k, {})["sections"] = _s

# The header of each connection form: title, one plain line, which way the connection goes, and for the
# route strip, the form fields holding their address and port ("in" = they connect to us).
FORM_HEAD = {
    "smpp-user": ("SMPP user", "They log in to our SMPP server with these details.", "in", "ip", ""),
    "http-user": ("HTTP user", "They send us SMS over HTTP with this key.", "in", "ip", ""),
    "smsc": ("SMSC", "We connect to their SMPP server and log in with the details they gave you.", "out",
             "ip", "port"),
    "client-smsc": ("Client SMSC", "We connect to the client's SMPP server and send them their SMS.", "out",
                    "host", "port"),
    "http-endpoint": ("HTTP endpoint", "We push each SMS to the client's web address.", "out", "url", ""),
    "wholesale-key": ("Wholesale HTTP key", "The supplier sends us traffic over HTTP with this key.", "in",
                      "ip", ""),
    "vendor-bind": ("Client bind", "We connect to the client's SMPP server and send them traffic.", "out",
                    "host", "port"),
    "origination-ip": ("Origination IP", "Calls come to us from this address.", "in", "ip", ""),
    "termination-ip": ("Termination IP", "We send calls to this address.", "out", "ip", ""),
}


# Short column names for the account page's small tables. The (i) on each header gives the full meaning.
PANEL_COLUMNS = {"title": "Name", "ip": "IP", "api_key": "API key", "url": "URL", "to_param": "Recipient field",
                 "from_param": "Sender field", "ip_type": "Match by", "priority": "Order", "address1": "Address",
                 "address2": "Line 2", "address3": "Line 3", "iban": "IBAN", "swift": "SWIFT", "key": "API key",
                 "surname": "Last name"}


def panel_label(kind, field, model):
    """A short plain-English column name for a panel field, e.g. "ip" -> "IP"."""
    return PANEL_COLUMNS.get(field) or model._meta.get_field(field).verbose_name


def _number_choice(choices, label, help_text):
    return forms.TypedChoiceField(choices=choices, coerce=int, empty_value=None, required=False,
                                  label=label, help_text=help_text)


class SmppLimitMixin:
    """Validate SMPP lengths on save without silently truncating pasted values."""

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        from django.core.validators import MaxLengthValidator
        for f, n, label in (("username", USERNAME_MAX, "username"), ("password", PASSWORD_MAX, "password"),
                            ("system_type", SYSTEM_TYPE_MAX, "system type")):
            if f in self.fields:
                field = self.fields[f]
                field.max_length = None
                field.widget.attrs.pop("maxlength", None)
                field.validators = [v for v in field.validators if not isinstance(v, MaxLengthValidator)]
                field.validators.append(MaxLengthValidator(n, message=f"SMPP allows a {label} of {n} characters at most."))
        if "username" in self.fields:
            self.fields["username"].error_messages["unique"] = "That login name is already used on the switch. Pick another."


def panel_form(kind):
    model, fields, _, _ = PANELS[kind]
    text = PANEL_TEXT.get(kind, {})
    widgets = {f: forms.PasswordInput(render_value=True) for f in fields if f in SECRET_FIELDS}
    labels, helps = text.get("labels", {}), text.get("help", {})
    base = forms.modelform_factory(model, fields=fields, widgets=widgets, labels=labels, help_texts=helps)
    attrs = {"advanced_fields": [f for f in text.get("advanced", []) if f in fields],
             "sections": text.get("sections", [])}
    for f, choices in text.get("choices", {}).items():
        attrs[f] = forms.ChoiceField(choices=choices, label=labels.get(f), help_text=helps.get(f))
    for names, choices in ((text.get("ton", []), TON_CHOICES), (text.get("npi", []), NPI_CHOICES)):
        for f in names:
            attrs[f] = _number_choice(choices, labels.get(f), helps.get(f))
    mixins = (SmppLimitMixin, FoldMixin) if kind in SMPP_LOGIN_PANELS else (FoldMixin,)
    return type(f"{model.__name__}PanelForm", (*mixins, base), attrs)


@require_any("customers", "money")
def account_list(request, kind=None):
    if kind not in ("supplier", "client"):
        k = request.GET.get("kind")
        return redirect("/clients/" if k == "client" else "/suppliers/")
    if kind == "supplier":
        qs = m.Account.objects.filter(is_supplier=True).annotate(
            n_groups=Count("billing_groups", distinct=True),
            n_numbers=Count("billing_groups__numbers", distinct=True),
            n_binds=Count("smpp_users", distinct=True) + Count("smscs", distinct=True)
            + Count("http_users", distinct=True))
    else:
        qs = m.Account.objects.filter(is_client=True).annotate(
            n_numbers=Count("allocations__number", filter=Q(allocations__ends_at__isnull=True), distinct=True),
            n_http=Count("http_endpoints", filter=Q(http_endpoints__enabled=True), distinct=True),
            n_smpp=Count("smpp_users", filter=Q(smpp_users__role="client", smpp_users__enabled=True),
                         distinct=True))
    q = request.GET.get("q", "").strip()
    if q:
        qs = qs.filter(Q(title__icontains=q) | Q(tags__icontains=q))
    return render(request, "crm/account_list.html", {"accounts": qs, "kind": kind, "q": q,
                                                     "nav": kind + "s"})


@require("customers")
def account_edit(request, pk=None):
    obj = get_object_or_404(m.Account, pk=pk) if pk else None
    requested_kind = request.GET.get("kind")
    kind = requested_kind if requested_kind in ("supplier", "client") else None
    initial = {"is_supplier": kind == "supplier", "is_client": kind == "client"} if not obj else None
    form = AccountForm(request.POST or None, instance=obj, initial=initial)
    if request.method == "POST" and form.is_valid():
        changes = form_changes(form)
        acc = form.save()
        log(request.user, "account.add" if not obj else "account.save", acc, changes=changes)
        messages.success(request, f"Saved {acc}.")
        return redirect("account_detail", acc.pk)
    return render(request, "crm/account_form.html", {
        "form": form, "obj": obj, "new_title": {"supplier": "New supplier", "client": "New client"}.get(kind, "New account"),
        "nav": obj.nav_key if obj else (kind or "supplier") + "s",
        "list_url": obj.list_url if obj else {"supplier": "/suppliers/", "client": "/clients/"}.get(kind, "/accounts/"),
        "list_label": obj.list_label if obj else {"supplier": "Suppliers", "client": "Clients"}.get(kind, "Accounts")})


@require_any("customers", "money")
def account_detail(request, pk):
    acc = get_object_or_404(m.Account, pk=pk)
    tab = request.GET.get("tab", "connections")
    if not can(request.user, "customers"):
        tab = "statement"  # finance-only logins see the money side of an account, not its binds
    if tab == "wholesale":
        return redirect("ws_account", acc.pk)
    if tab not in {"connections", "sms", "groups", "numbers", "statement", "users", "voice", "details"}:
        tab = "connections"
    panels = []
    for kind, (model, fields, label, group) in PANELS.items():
        rows = model.objects.filter(account=acc)
        cols = [f for f in fields if f not in SECRET_FIELDS][:5]
        title, sub, direction = PANEL_LOOK.get(kind, (label, "", ""))
        panels.append({"kind": kind, "label": label, "group": group, "rows": rows,
                       "title": title, "sub": sub, "dir": direction, "compact": kind in CONNECTION_PANELS,
                       "has_enabled": "enabled" in fields,
                       "cols": [panel_label(kind, c, model) for c in cols], "fields": cols})
    from inventory.models import Allocation, BillingGroup
    ctx = {"acc": acc, "tab": tab, "panels": panels, "nav": acc.nav_key,
           "groups": BillingGroup.objects.filter(supplier=acc).select_related("country", "currency"),
           "allocations": Allocation.objects.filter(client=acc, ends_at__isnull=True)
                          .select_related("number__billing_group__country")[:200],
           "users": acc.profile_set.select_related("user"),
           "show_manager": acc.account_manager_id and portal_team().count() > 1}
    if tab == "statement" and not can(request.user, "money"):
        raise PermissionDenied
    if tab == "statement":
        ctx.update(statement_context(request, acc))
        if request.GET.get("export") == "csv":
            resp = HttpResponse(st.rows_csv(ctx["rows"], ctx["by_label"]), content_type="text/csv")
            resp["Content-Disposition"] = (f'attachment; filename="{acc.title} {ctx["side"]} '
                                           f'{ctx["start"]:%Y%m%d}-{ctx["end"]:%Y%m%d}.csv"')
            return resp
    return render(request, "crm/account_detail.html", ctx)


@portal_view("money")
def client_statements(request):
    """Client portal: the client's own volumes and monthly statements (what we owe them)."""
    acc = client_account(request.user)
    if not acc:
        return redirect("client_list")
    # A client sees what it earned (statements) and, if it sends SMS through us, what it owes (invoices).
    mine = [s for s, ok in ((st.SUPPLIER, st.is_wholesale_customer(acc)), (st.CLIENT, acc.is_client)) if ok]
    ctx = statement_context(request, acc, mine or [st.CLIENT])
    ctx["breakdowns"] = [b for b in st.BREAKDOWNS if b[0] != "group"]  # billing groups are internal
    if ctx["by"] == "group":
        ctx["by"] = "day"
        ctx["rows"] = st.volumes(acc, ctx["side"], ctx["start"], ctx["end"], ctx["channel"], ctx["by"])
        ctx["t"], ctx["by_label"] = st.totals(ctx["rows"]), dict(st.BREAKDOWNS)[ctx["by"]]
    if request.GET.get("export") == "csv":
        resp = HttpResponse(st.rows_csv(ctx["rows"], ctx["by_label"]), content_type="text/csv")
        resp["Content-Disposition"] = f'attachment; filename="Statement {ctx["start"]:%Y%m%d}-{ctx["end"]:%Y%m%d}.csv"'
        return resp
    ctx.update({"acc": acc, "nav": "statements", "client_view": True,
                "sms_amount_label": "Earned" if ctx["side"] == st.CLIENT else "You owe"})
    return render(request, "crm/client_statements.html", ctx)


def statement_context(request, acc, sides=None):
    f = request.GET
    sides = sides or st.sides(acc) or [st.SUPPLIER]
    side = f.get("side") if f.get("side") in sides else sides[0]
    if f.get("date_range"):
        start, end = _date_range(f)
    else:  # default: this month so far
        first = timezone.localdate().replace(day=1)
        start, end = st.aware_range(first, timezone.localdate())
    by = f.get("by") if f.get("by") in dict(st.BREAKDOWNS) else "day"
    # SMS and voice are never shown together (Jaden, 2026-12-21). Default SMS, or Voice if that's all there is.
    channel = f.get("channel") if f.get("channel") in ("sms", "voice") else None
    rows = st.volumes(acc, side, start, end, channel or "sms", by)
    if channel is None:
        channel = "sms"
        if not rows:
            voice_rows = st.volumes(acc, side, start, end, "voice", by)
            if voice_rows:
                channel, rows = "voice", voice_rows
    docs = {}
    for x in acc.documents.filter(kind=st.kind_for(side)).order_by("number"):
        docs.setdefault(x.period_start, []).append(x)
    # One row per document; a period with charges in two currencies has two documents (#118).
    periods = [(st.period_key(a, b), st._label(a, b), x) for a, b in st.recent_periods(acc)
               for x in (docs.get(a) or [None])]
    return {"rows": rows, "t": st.totals(rows), "side": side, "sides": sides, "channel": channel, "by": by,
            "by_label": dict(st.BREAKDOWNS)[by], "breakdowns": st.BREAKDOWNS, "start": start, "end": end,
            "date_range": f"{start.astimezone():%Y-%m-%d %H:%M} - {end.astimezone():%Y-%m-%d %H:%M}",
            "doc_kind": st.kind_for(side),
            "period_rows": periods, "weekly": st.is_weekly(acc),
            "recipients": st.recipients(acc), "sms_amount_label": "Due in" if side == st.SUPPLIER else "Due out"}


@portal_view("money")
def document_view(request, pk, kind, period):
    acc = get_object_or_404(m.Account, pk=pk)
    if kind not in dict(m.Document.KINDS):
        raise Http404
    own = client_account(request.user)
    if own and (own.pk != acc.pk or kind == m.Document.INVOICE and not st.is_wholesale_customer(acc)):
        raise PermissionDenied  # a client sees only its own statements, and its invoices for SMS it sent us
    try:
        first, last = st.period_bounds(period)
    except ValueError:
        raise Http404
    # One document per currency (#118): ?currency=EUR picks one; without it, the account's own currency.
    code = st.pick_currency(acc, kind, first, last, (request.GET.get("currency") or "").upper()[:3] or None)
    doc = m.Document.objects.filter(account=acc, kind=kind, period_start=first, currency=code).first()
    ctx = st.document_context(acc, kind, first, last, doc, code)
    if request.GET.get("export") == "csv":
        resp = HttpResponse(st.rows_csv(ctx["daily"], "Day"), content_type="text/csv")
        resp["Content-Disposition"] = f'attachment; filename="{ctx["number"]}.csv"'
        return resp
    return render(request, "crm/document.html", ctx)


RESEND_GAP_SECONDS = 30


@require("customers", "money")
@require_POST
def document_send(request, pk):
    acc = get_object_or_404(m.Account, pk=pk)
    kind, period = request.POST.get("kind"), request.POST.get("period") or request.POST.get("month")
    if kind not in dict(m.Document.KINDS):
        raise Http404
    try:
        first, last = st.period_bounds(period)
    except (TypeError, ValueError):
        raise Http404
    code = (request.POST.get("currency") or "").upper()[:3]
    if code and code not in st.period_currencies(acc, kind, first, last):
        messages.error(request, f"{acc} has no charges in {code} for that period, so there's nothing to send.")
        return redirect(f"/accounts/{acc.pk}/?tab=statement&side={st.side_for(kind)}")
    docs = [st.create_document(acc, kind, first, last, code)] if code else st.create_documents(acc, kind, first, last)
    resend = bool(request.POST.get("resend"))
    for doc in docs:  # one per currency (#118)
        # One click = one email (#325): lock the document so a double click or a second tab waits here, then
        # re-check. A resend is refused if this document was sent in the last RESEND_GAP_SECONDS.
        with transaction.atomic():
            doc = m.Document.objects.select_for_update().get(pk=doc.pk)
            just_sent = doc.sent_at and doc.sent_at > timezone.now() - timedelta(seconds=RESEND_GAP_SECONDS)
            if doc.sent_at and (not resend or just_sent):
                messages.info(request, f"{doc} was already sent on {timezone.localtime(doc.sent_at):%d %b %Y %H:%M}.")
            elif st.send_document(doc):
                log(request.user, "document.send", acc, number=doc.number, to=doc.sent_to)
                messages.success(request, f"Sent {doc} to {doc.sent_to}.")
            else:
                messages.error(request, f"Couldn't send {doc}: {doc.last_error}")
    return redirect(f"/accounts/{acc.pk}/?tab=statement&side={st.side_for(kind)}")


@require("customers")
def panel_edit(request, pk, kind, item=None):
    if kind not in PANELS:
        raise Http404
    acc = get_object_or_404(m.Account, pk=pk)
    model, _, label, group = PANELS[kind]
    obj = get_object_or_404(model, pk=item, account=acc) if item else None
    Form = panel_form(kind)
    form = Form(request.POST or None, instance=obj)
    if request.method == "POST" and form.is_valid():
        changes = form_changes(form)
        o = form.save(commit=False)
        o.account = acc
        o.save()
        if hasattr(form, "save_m2m"):
            form.save_m2m()
        log(request.user, f"{kind}.{'save' if obj else 'add'}", f"{acc} / {o}", changes=changes)
        if kind == "smpp-user":
            messages.success(request, f"Saved the SMPP login {o}.")
        else:
            messages.success(request, f"Saved {label.split(' (')[0].lower()} “{o}”.")
        return redirect(f"/accounts/{acc.pk}/?tab={group}")
    head = FORM_HEAD.get(kind)
    return render(request, "crm/panel_form.html", {
        "form": form, "acc": acc, "label": label, "obj": obj, "kind": kind, "group": group, "nav": acc.nav_key,
        "head": head, "title": head[0] if head else label.split(" (")[0],
        "route": _route_strip(kind, head) if head else None,
        # Capture lives here, not in the account page's rows, which keep just Test and Edit (Jaden, 16 Dec).
        "can_capture": bool(obj) and kind in SMPP_LOGIN_PANELS and can(request.user, "customers", edit=True)})


def _route_strip(kind, head):
    """What the strip under a connection form's title shows: our end, their end, and how they join."""
    _, _, way, host_f, port_f = head
    voice = kind in ("origination-ip", "termination-ip")
    http = kind in ("http-user", "http-endpoint", "wholesale-key")
    link = "SIP calls" if voice else ("HTTP" if http else "SMPP bind")
    ours = settings.SHOWN_SERVER_IP + ("" if http else f" : {5060 if voice else settings.SHOWN_SMPP_PORT}")
    return {"way": way, "host": host_f, "port": port_f, "link": link, "ours": ours,
            "placeholder": "their web address" if kind == "http-endpoint" else "their address"}


# Connection panels shown compactly on the account page (name, status, actions); the row opens panel_view.
CONNECTION_PANELS = {"smpp-user", "http-user", "smsc", "client-smsc", "http-endpoint", "origination-ip",
                     "termination-ip"}
BIND_KINDS = {"smpp-user": BindEvent.SMPP_USER, "smsc": BindEvent.SMSC, "client-smsc": BindEvent.CLIENT_SMSC}


@require("customers")
def panel_view(request, pk, kind, item):
    """One connection's full details, read-only, with Test / Capture / Edit."""
    if kind not in PANELS:
        raise Http404
    acc = get_object_or_404(m.Account, pk=pk)
    model, _, label, group = PANELS[kind]
    obj = get_object_or_404(model, pk=item, account=acc)
    form = panel_form(kind)(instance=obj)
    details = []
    for n, f in form.fields.items():
        if is_secret(n):
            v = "Set (hidden)" if getattr(obj, n, "") else "Not set"
        else:
            v = plain(f, form.initial.get(n))
            if v in (None, "", "(empty)"):
                v = "Any IP" if n == "ip" else "—"
        details.append({"label": f.label or n, "value": "" if v in (None, "") else v, "help": f.help_text,
                        "mono": n in ("ip", "host", "port", "username", "url", "api_key", "system_type")})
    history = (BindEvent.objects.filter(account=acc, kind=BIND_KINDS[kind], bind_id=obj.pk)[:10]
               if kind in BIND_KINDS else None)
    title, sub, direction = PANEL_LOOK.get(kind, (label, "", ""))
    return render(request, "crm/panel_view.html", {
        "acc": acc, "obj": obj, "kind": kind, "group": group, "label": label, "title": title, "sub": sub,
        "dir": direction, "details": details, "history": history, "is_bind": kind in BIND_KINDS,
        "can_test": kind in ("client-smsc", "http-endpoint") or kind == "smpp-user" and obj.role == "client",
        "can_capture": kind in BIND_KINDS, "nav": acc.nav_key})


@require("customers")
@require_POST
def panel_delete(request, pk, kind, item):
    if kind not in PANELS:
        raise Http404
    acc = get_object_or_404(m.Account, pk=pk)
    model, _, label, group = PANELS[kind]
    obj = get_object_or_404(model, pk=item, account=acc)
    form = panel_form(kind)(instance=obj)
    was = {str(f.label or n): plain(f, form.initial.get(n)) for n, f in form.fields.items() if not is_secret(n)}
    log(request.user, f"{kind}.delete", f"{acc} / {obj}", removed=was)
    obj.delete()
    messages.success(request, f"Deleted {label.split(' (')[0].lower()}.")
    return redirect(f"/accounts/{acc.pk}/?tab={group}")


@require("customers")
def bind_status(request):
    return render(request, "crm/bind_status.html", {
        "smpp_users": m.SmppUser.objects.select_related("account").order_by("role", "account__title"),
        "http_users": m.HttpUser.objects.select_related("account"),
        "http_endpoints": m.HttpEndpoint.objects.select_related("account"),
        "smscs": m.Smsc.objects.select_related("account"), "nav": "binds",
        "client_smscs": m.ClientSmsc.objects.select_related("account"),
        "can_capture": can(request.user, "customers", edit=True),
        "history": BindEvent.objects.select_related("account")[:100]})
