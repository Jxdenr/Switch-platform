"""Phone menus (IVRs): their audio files, and what the voice switch does at each step of a call.

How a call to a number with a menu goes:

1. The supplier's call reaches the switch, which asks the app (voice/dialplan.py). The number has a menu,
   so the app answers: pick up the call and go to step 2 ("menu_<menu>_<number>").
2. Menu: play the greeting, wait for one key (play_and_get_digits), then go to step 3 with the key that
   was pressed ("ivr_<menu>_<number>_<key>"). No key, or a key that isn't a choice, plays it again up to
   the menu's tries, then counts as "No key pressed".
3. The key's choice: send the call to a Client or a SIP address, go to another menu, play a message,
   take a voicemail, or hang up.

Steps 2 and 3 live in the switch's "ivr" context, which only our own dialplan can send a call into
(carriers' calls always start in "public"). The names carry the menu and the number, and each step
checks the menu belongs to the same portal as the number.

Audio: typed words are turned into audio when the menu is saved, so the portal can play it back before
any call. Natural voices (the default) are made as MP3 by edge-tts, Microsoft Edge's free read-aloud
voices, which needs the switch to reach the internet; the old computer voices are made as WAV by flite.
The ready-made IVR library's audio ships in voice/library_audio/. Uploads may be WAV or MP3. Files live in
VOICE_MEDIA_DIR, which the switch sees at the same path.
"""
import logging
import os
import re
import shutil
import subprocess
import uuid as uuidlib
from pathlib import Path

from django.conf import settings

logger = logging.getLogger(__name__)

KEY_RE = re.compile(r"^[0-9*#]$")
MENU_RE = re.compile(r"^menu_(\d+)_(\d+)$")
CHOICE_RE = re.compile(r"^ivr_(\d+)_(\d+)_([0-9*#]?)$")


class AudioProblem(ValueError):
    pass


def media_dir():
    return Path(settings.VOICE_MEDIA_DIR)


def voicemail_dir():
    return media_dir() / "voicemail"


def _new_path(tenant_id, ext):
    folder = media_dir() / "ivr" / str(int(tenant_id))
    folder.mkdir(parents=True, exist_ok=True)
    return folder / f"{uuidlib.uuid4().hex}.{ext}"


def _inside_media(path):
    try:
        return Path(path).resolve().is_relative_to(media_dir().resolve())
    except (OSError, ValueError):
        return False


def remove(path):
    """Delete an old audio file (only ever one of ours)."""
    if path and _inside_media(path):
        try:
            os.remove(path)
        except OSError:
            pass


def sniff(head):
    """'wav' or 'mp3' from a file's first bytes, or None."""
    if head[:4] == b"RIFF" and head[8:12] == b"WAVE":
        return "wav"
    if head[:3] == b"ID3" or (len(head) > 1 and head[0] == 0xFF and head[1] & 0xE0 == 0xE0):
        return "mp3"
    return None


def save_upload(upload, tenant_id):
    """Keep an uploaded recording. Only WAV and MP3, which the switch plays as they are."""
    limit = settings.VOICE_UPLOAD_MAX_MB * 1024 * 1024
    if upload.size > limit:
        raise AudioProblem(f"That file is over {settings.VOICE_UPLOAD_MAX_MB} MB. A greeting is usually well under 1 MB.")
    head = upload.read(16)
    upload.seek(0)
    kind = sniff(head)
    if not kind:
        raise AudioProblem("That isn't a WAV or MP3 file. Save the recording as WAV or MP3 and upload it again.")
    path = _new_path(tenant_id, kind)
    with open(path, "wb") as out:
        for chunk in upload.chunks():
            out.write(chunk)
    os.chmod(path, 0o644)
    return str(path)


def flite_available():
    return bool(shutil.which("flite"))


def is_natural(voice):
    return bool(voice) and voice.endswith("Neural")


def _speak_natural(text, voice, tenant_id):
    import asyncio
    try:
        import edge_tts
    except ImportError:
        raise AudioProblem("Natural voices aren't installed on this copy of the switch. Upload a recording instead.")
    path = _new_path(tenant_id, "mp3")

    async def make():
        await asyncio.wait_for(edge_tts.Communicate(text, voice, rate="-5%").save(str(path)), timeout=45)

    try:
        asyncio.run(make())
        if path.stat().st_size < 1000:
            raise OSError("audio came back empty")
    except Exception as e:  # network, the free service refusing, a timeout
        logger.warning("edge-tts failed: %r", e)
        remove(str(path))
        raise AudioProblem("Couldn't reach the natural voice service just now, so the words weren't turned into "
                           "audio. Save again in a minute, or upload a recording.")
    os.chmod(path, 0o644)
    return str(path)


def speak(text, voice, tenant_id):
    """Turn typed words into audio with the chosen voice. Returns its path."""
    text = " ".join((text or "").split())[:1000]
    if not text:
        raise AudioProblem("Type the words to say.")
    if is_natural(voice):
        return _speak_natural(text, voice, tenant_id)
    if not flite_available():
        raise AudioProblem("The computer voice isn't installed on this copy of the switch, so typed words can't "
                           "be turned into audio here. Upload a recording instead.")
    path = _new_path(tenant_id, "wav")
    voice = voice if voice in ("slt", "rms", "awb", "kal") else "slt"
    try:
        # The text goes in as one argument, never through a shell.
        subprocess.run(["flite", "-voice", voice, "-t", text, "-o", str(path)], check=True, timeout=60,
                       capture_output=True)
    except (subprocess.SubprocessError, OSError) as e:
        logger.warning("flite failed: %s", e)
        raise AudioProblem("Couldn't make the audio from those words. Try shorter text, or upload a recording.")
    os.chmod(path, 0o644)
    return str(path)


# ---------- the switch's steps ----------

def _q(text):
    """A file path or word for the switch's dialplan: our own paths only, but strip anything that could
    start a FreeSWITCH expansion or split an argument."""
    return "".join(ch for ch in str(text) if ch not in "${}\n\r '\"")


def _play(path):
    return _q(path) if path else "silence_stream://250"


def entry_actions(menu_id, number_pk, max_seconds):
    """Step 1, in the public context: pick up, then go to the menu.

    A menu call lasts until the caller hangs up (Jaden, 22 Dec 2026), even one that loops like "Please wait".
    The only timer is the one every call has: the range's Max duration if set, else the platform ceiling
    (VOICE_MAX_CALL_HOURS), which only catches calls whose hang-up never reached us. A line that has gone
    dead (no audio for media_timeout) is also ended, see voice/dialplan.py."""
    limit = int(max_seconds)
    return [("set", f"switch_ivr={int(menu_id)}"),
            # Transfer replaces destination_number with the menu step.
            ("set", "switch_raw_number=${destination_number}"),
            ("answer", ""),
            ("sched_hangup", f"+{limit} ALLOTTED_TIMEOUT"),
            ("sleep", "300"),
            ("transfer", f"menu_{int(menu_id)}_{int(number_pk)} XML ivr")]


def invalid_actions(menu_id, number, supplier_id, reason_key, max_seconds=0):
    """A Supplier's call to an invalid number (their own test calls, Jaden 22 Dec 2026): answered, and the
    menu's greeting repeats until the caller hangs up or max_seconds (the Supplier's "Longest call to an
    invalid number", else the platform ceiling, see dialplan._call_limit) runs out. The switch_invalid* variables come back in the call record,
    which lists it as Invalid and bills the Supplier from their Calls rate card (voice/billing.py)."""
    from .models import Ivr
    menu = Ivr.unscoped.filter(pk=menu_id).first()
    if not menu or not menu.greeting_file:
        return [("set", "switch_sip_code=404"), ("set", "disable_q850_reason=true"),
                ("set", "sip_rh_Reason=Q.850;cause=1"), ("respond", "404 Not Found")]
    limit = int(max_seconds)
    return [("set", f"switch_ivr={int(menu.pk)}"),
            ("set", f"switch_route_number={_q(number)}"),
            ("set", f"switch_invalid={_q(reason_key)}"),
            ("set", f"switch_invalid_supplier={int(supplier_id)}"),
            ("set", "media_timeout=300000"),
            ("answer", ""),
            ("sched_hangup", f"+{limit} ALLOTTED_TIMEOUT"),
            ("sleep", "300"),
            ("endless_playback", _play(menu.greeting_file))]


def _find(menu_id, number_pk):
    """The menu and number, only if they belong to the same portal."""
    from inventory.models import Number
    from .models import Ivr
    num = Number.unscoped.select_related("billing_group").filter(pk=number_pk).first()
    menu = Ivr.unscoped.filter(pk=menu_id).first()
    if not num or not menu or menu.tenant_id != num.tenant_id:
        return None, None
    return menu, num


def menu_actions(menu, number):
    keys = list(menu.options.exclude(key="none").values_list("key", flat=True))
    regex = "^[" + "".join("\\" + k if k in "*#" else k for k in keys) + "]$" if keys else "^$"
    wait_ms = max(1, min(menu.wait_seconds or 5, 30)) * 1000
    tries = max(1, min(menu.tries or 3, 10))
    return [
        ("unset", "ivr_digit"),
        # min 1 key, max 1 key, tries, wait, no terminator key, greeting, wrong-key message, variable, valid keys
        ("play_and_get_digits", f"1 1 {tries} {wait_ms} none {_play(menu.greeting_file)} "
                                f"{_play(menu.invalid_file)} ivr_digit {regex} 1000"),
        ("transfer", f"ivr_{menu.pk}_{number.pk}_${{ivr_digit}} XML ivr"),
    ]


def _send(number_str, targets, client=None, *, caller="", trunk=""):
    from .routing import trunk_route
    usable, bridge = trunk_route(number_str, targets, caller=caller, trunk=trunk)
    if not usable:
        return [("hangup", "NO_ROUTE_DESTINATION")]
    acts = []
    if client is not None:
        acts.append(("set", f"switch_ivr_client={client.pk}"))
        acts.append(("set", f"switch_trunk={trunk or 'Main'}"))
    return acts + [("set", "hangup_after_bridge=true"), ("set", "call_timeout=60"), ("bridge", bridge)]


def _client_targets(account_id):
    from crm.models import TerminationIp
    return list(TerminationIp.unscoped.filter(account_id=account_id).order_by("priority", "pk"))


def choice_actions(menu, number, key, caller=""):
    from crm.models import Account
    from inventory.models import Allocation
    from .models import IvrOption
    opt = menu.options.filter(key=key or "none").first() if (not key or KEY_RE.match(key)) else None
    acts = [("set", f"switch_ivr_key={key or 'none'}")]
    if not opt:
        return acts + [("hangup", "NORMAL_CLEARING")]
    if opt.action == IvrOption.CLIENT:
        alloc = (Allocation.unscoped.select_related("client")
                 .filter(number=number, channel="voice", ends_at__isnull=True).first())
        if not alloc:
            return acts + [("hangup", "NO_ROUTE_DESTINATION")]
        return acts + _send(number.number, _client_targets(alloc.client_id), alloc.client, caller=caller, trunk=alloc.trunk)
    if opt.action == IvrOption.OTHER_CLIENT:
        acc = Account.unscoped.filter(pk=opt.target_client_id, tenant_id=menu.tenant_id).first()
        if not acc:
            return acts + [("hangup", "NO_ROUTE_DESTINATION")]
        return acts + _send(number.number, _client_targets(acc.pk), acc, caller=caller)
    if opt.action == IvrOption.SIP:
        dial = re.sub(r"\D", "", opt.target_number or "") or number.number
        return acts + _send(dial, [opt.target_address])
    if opt.action in (IvrOption.MENU, IvrOption.REPEAT):
        nxt = menu if opt.action == IvrOption.REPEAT else opt.target_menu
        if not nxt or nxt.tenant_id != menu.tenant_id:
            return acts + [("hangup", "NORMAL_CLEARING")]
        return acts + [("transfer", f"menu_{nxt.pk}_{number.pk} XML ivr")]
    if opt.action == IvrOption.MESSAGE:
        return acts + ([("playback", _play(opt.message_file))] if opt.message_file else []) + [
            ("hangup", "NORMAL_CLEARING")]
    if opt.action == IvrOption.VOICEMAIL:
        seconds = max(5, min(opt.max_seconds or 120, 600))
        # ${uuid} is the switch's own call id, filled in by the switch; the folder is ours.
        path = _q(voicemail_dir()) + "/${uuid}.wav"
        return acts + ([("playback", _play(opt.message_file))] if opt.message_file else []) + [
            ("playback", "tone_stream://%(400,0,800)"),
            ("set", "switch_voicemail=" + path),
            # Stop after this long, or after 4 seconds of silence once they stop talking.
            ("record", f"{path} {seconds} 200 4"),
            ("hangup", "NORMAL_CLEARING"),
        ]
    return acts + [("hangup", "NORMAL_CLEARING")]


def step(destination, caller=""):
    """Actions for one call step in the ivr context, or None if the step isn't one of ours."""
    m = MENU_RE.match(destination or "")
    if m:
        menu, number = _find(int(m.group(1)), int(m.group(2)))
        return menu_actions(menu, number) if menu else [("hangup", "NORMAL_CLEARING")]
    m = CHOICE_RE.match(destination or "")
    if m:
        menu, number = _find(int(m.group(1)), int(m.group(2)))
        return choice_actions(menu, number, m.group(3), caller) if menu else [("hangup", "NORMAL_CLEARING")]
    return None
