"""Give a portal its copy of the ready-made IVR library (voice/library.py).

Called when someone opens the IVRs page or a page that picks an IVR for numbers, so every portal, old or
new, has all of them without a deploy step. Each menu is added once: a portal that deletes one doesn't get
it back. A menu whose audio hasn't been made yet (voice/library_audio/<key>.mp3) is skipped until it is.
"""
import os
import shutil
from pathlib import Path

from django.db import IntegrityError, transaction

from core.tenancy import current_id
from . import ivr as media
from . import library
from .models import Ivr, IvrLibraryAdded, IvrOption

AUDIO_DIR = Path(__file__).resolve().parent / "library_audio"
# "Please wait" is said again after this many seconds of quiet (Jaden, 22 Dec 2026: "repeat every 5 seconds").
PAUSE_SECONDS = 5


def _audio(key):
    return AUDIO_DIR / f"{key}.mp3"


def _copy(key, tenant_id):
    """Copy one library clip into the portal's own audio folder, so editing the menu never touches the
    shipped file. Returns the new path."""
    path = media._new_path(tenant_id, "mp3")
    shutil.copyfile(_audio(key), path)
    os.chmod(path, 0o644)
    return str(path)


def _please_wait(key, language, voice, text, tenant_id):
    menu = Ivr.objects.create(
        title=library.please_wait_title(language, key), greeting_source=Ivr.TEXT, greeting_text=text,
        voice=voice, wait_seconds=PAUSE_SECONDS, tries=1, invalid_text="", library_key=key,
        greeting_file=_copy(key, tenant_id))
    # Nothing to press: when the words end, say them again, until the caller hangs up (or the hour is up).
    IvrOption.objects.create(ivr=menu, key="none", action=IvrOption.REPEAT, label="Say it again")
    return menu


def _example(ex, tenant_id):
    menu = Ivr.objects.create(
        title=ex["title"], greeting_source=Ivr.TEXT, greeting_text=ex["greeting"], voice=library.EN_VOICE,
        wait_seconds=5, tries=ex["tries"], invalid_text=ex["invalid"], library_key=ex["key"],
        greeting_file=_copy(ex["key"], tenant_id), invalid_file=_copy("invalid-en", tenant_id))
    for o in ex["options"]:
        IvrOption.objects.create(
            ivr=menu, key=o["key"], label=o["label"], action=o["action"], message_text=o.get("message", ""),
            message_file=_copy(o["clip"], tenant_id) if o.get("clip") else "", max_seconds=120)
    return menu


def _ready(keys):
    return all(_audio(k).exists() for k in keys)


def ensure_library(tenant_id=None):
    """Add any library menu this portal hasn't had yet. Returns how many were added."""
    tenant_id = tenant_id or current_id()
    if not tenant_id:
        return 0
    done = set(IvrLibraryAdded.objects.values_list("key", flat=True))
    jobs = []
    for key, language, voice, text in library.PLEASE_WAIT:
        if key not in done and _ready([key]):
            jobs.append((key, lambda k=key, l=language, v=voice, t=text: _please_wait(k, l, v, t, tenant_id)))
    for ex in library.EXAMPLES:
        clips = [ex["key"], "invalid-en"] + [o["clip"] for o in ex["options"] if o.get("clip")]
        if ex["key"] not in done and _ready(clips):
            jobs.append((ex["key"], lambda e=ex: _example(e, tenant_id)))
    added = 0
    for key, make in jobs:
        try:
            with transaction.atomic():
                IvrLibraryAdded.objects.create(key=key)  # first: two page loads at once add it only once
                make()
            added += 1
        except IntegrityError:
            continue
    return added


def default_menu():
    """The portal's "Please wait" menu, the IVR picked for numbers unless someone chooses another."""
    ensure_library()
    return Ivr.objects.filter(library_key=library.DEFAULT).first()
