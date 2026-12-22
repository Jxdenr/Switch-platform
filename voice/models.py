"""Call detail records (CDRs). One row per inbound call to one of our numbers.

Fields follow the old platform's CDR screen (FreeSWITCH names), plus the routing and
billing we work out when the CDR arrives.
"""
from django.db import models

from core.tenancy import TenantOwned
from wholesale.models import RoutePlan


class Call(TenantOwned):
    trunk = models.CharField(max_length=48, blank=True, default="")
    uuid = models.CharField(max_length=64, unique=True)
    start_stamp = models.DateTimeField(db_index=True)
    answer_stamp = models.DateTimeField(null=True, blank=True)
    end_stamp = models.DateTimeField(null=True, blank=True)
    duration = models.PositiveIntegerField(default=0, help_text="Seconds from start to end")
    billsec = models.PositiveIntegerField(default=0, help_text="Answered seconds (from the switch)")
    billable_seconds = models.PositiveIntegerField(default=0, help_text="After increments and minimum duration")
    pdd_ms = models.PositiveIntegerField(null=True, blank=True, help_text="Post-dial delay")
    raw_number_called = models.TextField(blank=True, default="", help_text="Original dialled number before Supplier trunk formatting.")
    number_called = models.CharField(max_length=32, db_index=True)
    caller_id = models.CharField(max_length=64, blank=True)
    cnam = models.CharField(max_length=64, blank=True)
    from_ip = models.CharField(max_length=64, blank=True)
    remote_media_ip = models.CharField(max_length=64, blank=True)
    hangup_cause = models.CharField(max_length=40, blank=True)
    hangup_cause_q850 = models.PositiveSmallIntegerField(null=True, blank=True)
    proto_specific_cause = models.CharField(max_length=40, blank=True)
    sip_hangup_disposition = models.CharField(max_length=40, blank=True)
    sip_code = models.PositiveSmallIntegerField(null=True, blank=True, db_index=True,
                                                help_text="Final SIP response on the call, e.g. 486 or 503")
    refused_by_us = models.BooleanField(null=True, blank=True, help_text="Whether our switch refused the call. Unknown on older records.")
    mos_in = models.DecimalField(max_digits=4, decimal_places=2, null=True, blank=True)
    # routing
    number = models.ForeignKey("inventory.Number", null=True, blank=True, on_delete=models.SET_NULL)
    billing_group = models.ForeignKey("inventory.BillingGroup", null=True, blank=True, on_delete=models.SET_NULL)
    supplier = models.ForeignKey("crm.Account", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    client = models.ForeignKey("crm.Account", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    service = models.CharField(max_length=30, blank=True)
    country = models.ForeignKey("core.Country", null=True, blank=True, on_delete=models.SET_NULL, related_name="+",
                                help_text="Where the call went: our number's country, or the number dialled for "
                                          "calls carried on. Used for margins by route.")
    # phone menu (IVR): which one answered, the key pressed, and how long the Client then had the call
    ivr = models.ForeignKey("voice.Ivr", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    ivr_key = models.CharField(max_length=4, blank=True)
    invalid_reason = models.CharField(
        max_length=40, blank=True, db_index=True,
        help_text="Set when the number called isn't a real number (wrong length, unknown country code, unused "
                  "range): a Supplier's test call, answered with its country's message and billed to them. See "
                  "voice/validity.py.")
    client_seconds = models.PositiveIntegerField(
        null=True, blank=True, help_text="Calls through a phone menu: answered seconds after it was passed to the "
                                         "Client (what Money out is worked out on). Blank = same as billsec.")
    # billing, copied in when the CDR arrives (per minute rates)
    currency = models.CharField(max_length=3, blank=True)
    payment_terms = models.CharField(max_length=30, blank=True)
    rate_in = models.DecimalField(max_digits=10, decimal_places=5, default=0)
    rate_out = models.DecimalField(max_digits=10, decimal_places=5, default=0)
    due_in = models.DecimalField(max_digits=12, decimal_places=5, default=0)
    due_out = models.DecimalField(max_digits=12, decimal_places=5, default=0)

    class Meta:
        ordering = ["-start_stamp"]
        indexes = [models.Index(fields=["client", "start_stamp"]), models.Index(fields=["supplier", "start_stamp"])]

    def __str__(self):
        return f"{self.caller_id} -> {self.number_called}"

    @property
    def connected(self):
        return self.billsec > 0


class ActiveCall(TenantOwned):
    """A call we said yes to at call setup and haven't had the CDR (or hang-up) for yet.
    Used by the optional limits: a range's max concurrent and overlapping calls, a Client's max calls at
    once (Account.voice_channels)."""

    uuid = models.CharField(max_length=64, unique=True)
    number = models.ForeignKey("inventory.Number", null=True, blank=True, on_delete=models.CASCADE, related_name="+")
    billing_group = models.ForeignKey("inventory.BillingGroup", null=True, blank=True, on_delete=models.CASCADE,
                                      related_name="+")
    # Calls we carry on to Clients (no number of ours). client = the Client tried first, whose "Max calls at
    # once" the call counts towards.
    supplier = models.ForeignKey("crm.Account", null=True, blank=True, on_delete=models.CASCADE, related_name="+")
    client = models.ForeignKey("crm.Account", null=True, blank=True, on_delete=models.CASCADE, related_name="+")
    started_at = models.DateTimeField(db_index=True)

    def __str__(self):
        return f"{self.uuid} {self.number}"


# ---------- IVRs: our own phone menus ----------

from . import library as _library

# Natural (neural) voices, one per language in the IVR library. Typed words are read by edge-tts.
NATURAL_VOICES = [(v, f"Natural voice - {lang}") for _k, lang, v, _t in _library.PLEASE_WAIT]
# The switch's old built-in computer voice (flite). Kept so older menus still read the same way.
COMPUTER_VOICES = [("slt", "Computer voice - woman, American"), ("rms", "Computer voice - man, American"),
                   ("awb", "Computer voice - man, Scottish"), ("kal", "Computer voice - robotic")]
VOICES = NATURAL_VOICES + COMPUTER_VOICES


class Ivr(TenantOwned):
    """A phone menu ("Press 1 for sales...") that answers calls to the numbers it is put on.

    The greeting is either words typed in (read out by a voice) or an uploaded
    recording. Each key does one thing (IvrOption). Nothing changes for a number until a menu is put on it."""

    TEXT, UPLOAD = "text", "upload"
    SOURCES = [(TEXT, "Type the words (a natural voice reads them)"), (UPLOAD, "Upload a recording (WAV or MP3)")]

    title = models.CharField("Name", max_length=80, help_text="Only you see this, e.g. 'Main menu' or 'Out of hours'.")
    greeting_source = models.CharField("Greeting", max_length=6, choices=SOURCES, default=TEXT)
    greeting_text = models.TextField(
        "Words to say", blank=True, max_length=1000,
        help_text="What callers hear first, e.g. 'Thanks for calling. Press 1 for sales, 2 for support.' Say "
                  "every key yourself: the switch doesn't add anything.")
    greeting_file = models.CharField(max_length=200, blank=True, editable=False,
                                     help_text="Path of the audio file under VOICE_MEDIA_DIR.")
    voice = models.CharField(
        "Voice", max_length=40, choices=VOICES, default=_library.EN_VOICE,
        help_text="Who reads typed words, here and in this menu's messages. Natural voices sound like a real "
                  "person; pick the caller's language and type the words in that language. Natural voices are "
                  "made by Microsoft's free Edge read-aloud service: the words you type here are sent to it when "
                  "you save.")
    wait_seconds = models.PositiveSmallIntegerField(
        "Wait for a key", default=5,
        help_text="Seconds we wait for a key after the greeting ends.")
    tries = models.PositiveSmallIntegerField(
        "Times to play it", default=3,
        help_text="How many times the greeting is played when nobody presses a key or the key isn't a choice. "
                  "After that, the 'No key pressed' choice happens (hang up if there isn't one).")
    invalid_text = models.CharField(
        "Wrong key message", max_length=200, blank=True, default="Sorry, that isn't one of the choices.",
        help_text="Said when someone presses a key that isn't a choice, before the greeting plays again. "
                  "Leave blank to just play the greeting again.")
    invalid_file = models.CharField(max_length=200, blank=True, editable=False)
    library_key = models.CharField(max_length=40, blank=True, editable=False, db_index=True,
                                   help_text="Set on ready-made menus from the IVR library (voice/library.py).")
    for_invalid_numbers = models.BooleanField(
        "Use for invalid numbers", default=False,
        help_text="Played to a Supplier's test calls to invalid numbers (when that Supplier has 'Connect calls to "
                  "invalid numbers' on), instead of the ready-made 'Please wait' in the country's language. Pick the "
                  "countries below; with none picked it is used for every country without its own. Keys aren't used here.")
    invalid_countries = models.ManyToManyField(
        "core.Country", blank=True, related_name="+", verbose_name="Countries",
        help_text="Which countries' invalid numbers this menu answers, e.g. Haiti for a French/Creole message. "
                  "Leave empty to make it the menu for all other countries.")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["title"]

    def __str__(self):
        return self.title


class IvrLibraryAdded(TenantOwned):
    """A ready-made menu this portal has been given once. Deleting the menu keeps this, so it stays deleted."""

    key = models.CharField(max_length=40)
    added_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["tenant", "key"], name="library_menu_once_per_portal")]


class IvrOption(TenantOwned):
    """What one key does in a menu. Key "none" is what happens when nobody presses anything."""

    KEYS = [(k, k) for k in "1234567890"] + [("*", "*"), ("#", "#"), ("none", "No key pressed")]
    CLIENT, OTHER_CLIENT, SIP, MENU, MESSAGE, VOICEMAIL, REPEAT, HANGUP = (
        "client", "account", "sip", "menu", "message", "voicemail", "repeat", "hangup")
    ACTIONS = [
        (CLIENT, "Send the call to the number's Client"),
        (OTHER_CLIENT, "Send the call to another Client"),
        (SIP, "Send the call to a SIP address"),
        (MENU, "Go to another menu"),
        (MESSAGE, "Play a message, then hang up"),
        (VOICEMAIL, "Take a voicemail"),
        (REPEAT, "Play this menu again"),
        (HANGUP, "Hang up"),
    ]

    ivr = models.ForeignKey(Ivr, on_delete=models.CASCADE, related_name="options")
    key = models.CharField(max_length=4, choices=KEYS)
    label = models.CharField(max_length=60, blank=True, help_text="What the key is for, e.g. 'Sales'. Only you see it.")
    action = models.CharField(max_length=10, choices=ACTIONS, default=CLIENT)
    target_client = models.ForeignKey("crm.Account", null=True, blank=True, on_delete=models.SET_NULL,
                                      related_name="+")
    target_menu = models.ForeignKey(Ivr, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    target_address = models.CharField(max_length=120, blank=True,
                                      help_text="IP or host name, with :port if it isn't 5060.")
    target_number = models.CharField(max_length=32, blank=True,
                                     help_text="The number to ask for there. Blank = the number the caller dialled.")
    message_text = models.CharField(max_length=500, blank=True)
    message_file = models.CharField(max_length=200, blank=True, editable=False)
    max_seconds = models.PositiveSmallIntegerField(default=120, help_text="Voicemail: longest message, in seconds.")

    class Meta:
        ordering = ["ivr", "key"]
        constraints = [models.UniqueConstraint(fields=["ivr", "key"], name="one_choice_per_key")]

    def __str__(self):
        return f"{self.ivr}: {self.key}"


class Voicemail(TenantOwned):
    """A message left through a menu's "Take a voicemail" choice. The audio is a WAV file on the switch."""

    call_uuid = models.CharField(max_length=64, unique=True)
    number = models.ForeignKey("inventory.Number", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    ivr = models.ForeignKey(Ivr, null=True, blank=True, on_delete=models.SET_NULL, related_name="voicemails")
    caller_id = models.CharField(max_length=64, blank=True)
    seconds = models.PositiveIntegerField(default=0)
    file = models.CharField(max_length=200)
    created_at = models.DateTimeField(db_index=True)
    heard = models.BooleanField(default=False)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"Voicemail from {self.caller_id or 'unknown'}"


class CallSetupRate(models.Model):
    """How many new calls a Supplier sent us in the current second (Account.voice_cps). Platform level:
    one row per Supplier, read and written inside one locked update."""

    account = models.OneToOneField("crm.Account", on_delete=models.CASCADE, related_name="+")
    second = models.BigIntegerField(default=0)
    count = models.PositiveIntegerField(default=0)


VOICE_MODES = [(key, label) for key, label in RoutePlan.MODES if key != RoutePlan.QUALITY]


class VoicePlan(TenantOwned):
    supplier = models.ForeignKey("crm.Account", on_delete=models.CASCADE, help_text="Apply only to calls this Supplier carries on.")
    country = models.ForeignKey("core.Country", on_delete=models.CASCADE, help_text="Destination country for these calls.")
    network = models.ForeignKey("wholesale.Network", null=True, blank=True, on_delete=models.CASCADE, help_text="Leave blank for all networks in the country.")
    prefix = models.CharField(max_length=15, blank=True, help_text="Optional international prefix in digits, including the country code. The longest match wins.")
    mode = models.CharField(max_length=8, default="lcr", choices=VOICE_MODES, help_text="Choose the cheapest Client, a fixed order or a weighted first choice.")

    def __str__(self):
        return f"{self.supplier} / {self.country} / {self.network or 'all networks'} / {self.prefix or 'all prefixes'}"

    class Meta:
        constraints = [models.UniqueConstraint(fields=["supplier", "country", "network", "prefix"], name="voice_destination_once"),
                       models.UniqueConstraint(fields=["supplier", "country", "prefix"], condition=models.Q(network__isnull=True), name="voice_country_once")]


class VoiceEntry(TenantOwned):
    trunk = models.CharField(max_length=48, blank=True, default="")
    plan = models.ForeignKey("voice.VoicePlan", on_delete=models.CASCADE, related_name="entries")
    client = models.ForeignKey("crm.Account", on_delete=models.CASCADE, help_text="Wholesale Client for this destination.")
    priority = models.PositiveSmallIntegerField(default=1, help_text="Smaller numbers go first in priority order. Equal priorities use least cost.")
    share = models.PositiveSmallIntegerField(default=0, help_text="First choice weight from 0 to 100. Zero means failover only when another eligible Client has a weight.")
    blocked = models.BooleanField(default=False, help_text="Never send matching calls to this Client, even under a more specific plan.")

    class Meta:
        constraints = [models.UniqueConstraint(fields=["plan", "client"], name="voice_client_once")]
