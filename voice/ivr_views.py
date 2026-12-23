"""Portal pages for phone menus (IVRs) and the voicemails they take. See voice/ivr.py for the switch side."""
from django import forms
from django.contrib import messages
from django.db import transaction
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from core.access import can_edit, require
from core.environment import voice_address_problem
from core.models import log
from crm.models import Account
from inventory.models import Number
from . import ivr as media
from .models import Ivr, IvrOption, Voicemail
from .routing import TARGET_RE


class IvrForm(forms.ModelForm):
    greeting_upload = forms.FileField(
        label="Recording", required=False,
        help_text="A WAV or MP3 file of the greeting, recorded the way callers should hear it. Up to 10 MB.")

    class Meta:
        model = Ivr
        fields = ["title", "greeting_source", "greeting_text", "voice", "wait_seconds", "tries", "invalid_text",
                  "for_invalid_numbers", "invalid_countries"]
        widgets = {"greeting_source": forms.RadioSelect, "greeting_text": forms.Textarea(attrs={"rows": 3}),
                   "invalid_countries": forms.SelectMultiple(attrs={"size": 8})}

    def clean_wait_seconds(self):
        v = self.cleaned_data["wait_seconds"]
        if not 1 <= v <= 30:
            raise forms.ValidationError("Pick between 1 and 30 seconds.")
        return v

    def clean_tries(self):
        v = self.cleaned_data["tries"]
        if not 1 <= v <= 10:
            raise forms.ValidationError("Pick between 1 and 10 times.")
        return v

    def clean(self):
        d = super().clean()
        if d.get("greeting_source") == Ivr.TEXT and not (d.get("greeting_text") or "").strip():
            self.add_error("greeting_text", "Type the words callers should hear.")
        if (d.get("greeting_source") == Ivr.UPLOAD and not d.get("greeting_upload")
                and not (self.instance.pk and self.instance.greeting_source == Ivr.UPLOAD
                         and self.instance.greeting_file)):
            self.add_error("greeting_upload", "Upload the recording.")
        return d


def _voice_numbers():
    return (Number.objects.filter(billing_group__routing_type__in=["voice", "both"])
            .select_related("billing_group", "ivr").order_by("number"))


@require("voice")
def menu_list(request):
    from . import library
    from .library_setup import ensure_library
    ensure_library()
    languages = {k: lang for k, lang, _v, _t in library.PLEASE_WAIT}
    menus = list(Ivr.objects.prefetch_related("options"))
    # Ready-made "Please wait" menus first (the default at the top), then the rest by name.
    order = {k: i for i, (k, *_r) in enumerate(library.PLEASE_WAIT)}
    menus.sort(key=lambda m: (0 if m.library_key in order else 1, order.get(m.library_key, 0), m.title.lower()))
    counts = {}
    for n in Number.objects.filter(ivr__isnull=False).values_list("ivr_id", flat=True):
        counts[n] = counts.get(n, 0) + 1
    for m in menus:
        m.n_numbers = counts.get(m.pk, 0)
        m.n_keys = len([o for o in m.options.all() if o.key != "none"])
        m.language = languages.get(m.library_key, "")
        m.is_default = m.library_key == library.DEFAULT
    unheard = Voicemail.objects.filter(heard=False).count()
    return render(request, "voice/menus.html", {"menus": menus, "nav": "ivrs", "unheard": unheard,
                                                "n_languages": len(library.PLEASE_WAIT),
                                                "can_edit": can_edit(request.user)})


def _option_rows(menu, post=None):
    """One row per key, filled from the saved choices (or the form being sent back)."""
    saved = {o.key: o for o in menu.options.all()} if menu and menu.pk else {}
    rows = []
    for key, label in IvrOption.KEYS:
        o = saved.get(key)
        row = {"key": key, "label_key": label, "id": key.replace("*", "star").replace("#", "hash"),
               "action": o.action if o else "", "label": o.label if o else "",
               "target_client": o.target_client_id if o else None, "target_menu": o.target_menu_id if o else None,
               "target_address": o.target_address if o else "", "target_number": o.target_number if o else "",
               "message_text": o.message_text if o else "", "message_file": o.message_file if o else "",
               "max_seconds": o.max_seconds if o else 120, "pk": o.pk if o else None}
        if post is not None:
            p = row["id"]
            row.update(action=post.get(f"act_{p}", ""), label=post.get(f"label_{p}", "")[:60],
                       target_client=post.get(f"client_{p}") or None, target_menu=post.get(f"menu_{p}") or None,
                       target_address=post.get(f"addr_{p}", "").strip()[:120],
                       target_number=post.get(f"num_{p}", "").strip()[:32],
                       message_text=post.get(f"msg_{p}", "").strip()[:500],
                       max_seconds=post.get(f"max_{p}") or 120)
        rows.append(row)
    return rows


def _check_rows(rows, menu):
    problems = []
    clients = set(Account.objects.filter(is_client=True).values_list("pk", flat=True))
    menus = set(Ivr.objects.values_list("pk", flat=True))
    for r in rows:
        a, k = r["action"], r["label_key"]
        if not a:
            continue
        if a not in dict(IvrOption.ACTIONS):
            problems.append(f"Key {k}: pick what it does.")
        elif a == IvrOption.OTHER_CLIENT and (not str(r["target_client"]).isdigit() or int(r["target_client"]) not in clients):
            problems.append(f"Key {k}: pick the Client to send calls to.")
        elif a == IvrOption.MENU and (not str(r["target_menu"]).isdigit() or int(r["target_menu"]) not in menus
                                      or (menu.pk and int(r["target_menu"]) == menu.pk)):
            problems.append(f"Key {k}: pick another menu (use 'Play this menu again' for the same one).")
        elif a == IvrOption.SIP:
            if not TARGET_RE.match(r["target_address"] or ""):
                problems.append(f"Key {k}: type the SIP address as an IP or host name, with :port only if it "
                                "isn't 5060, e.g. 203.0.113.20 or pbx.example.com:5080.")
            elif voice_address_problem(r["target_address"]):
                problems.append(f"Key {k}: {voice_address_problem(r['target_address'])}")
            if r["target_number"] and not r["target_number"].lstrip("+").isdigit():
                problems.append(f"Key {k}: the number to ask for is digits only.")
        elif a in (IvrOption.MESSAGE,) and not r["message_text"] and not r["message_file"]:
            problems.append(f"Key {k}: type the message to play.")
        elif a == IvrOption.VOICEMAIL:
            try:
                s = int(r["max_seconds"])
                if not 10 <= s <= 600:
                    raise ValueError
            except (TypeError, ValueError):
                problems.append(f"Key {k}: a voicemail can be 10 to 600 seconds long.")
    if not any(r["action"] for r in rows):
        problems.append("Give at least one key (or No key pressed) something to do.")
    return problems


def _save_audio(menu, form, tenant_id):
    """Make or keep the greeting and wrong-key audio. Returns the old files to delete once saved."""
    old = []
    d = form.cleaned_data
    if d["greeting_source"] == Ivr.UPLOAD and d.get("greeting_upload"):
        old.append(menu.greeting_file)
        menu.greeting_file = media.save_upload(d["greeting_upload"], tenant_id)
    elif d["greeting_source"] == Ivr.TEXT:
        changed = (not menu.greeting_file or "greeting_text" in form.changed_data or "voice" in form.changed_data
                   or "greeting_source" in form.changed_data)
        if changed:
            old.append(menu.greeting_file)
            menu.greeting_file = media.speak(d["greeting_text"], d["voice"], tenant_id)
    if (d.get("invalid_text") or "").strip():
        if not menu.invalid_file or "invalid_text" in form.changed_data or "voice" in form.changed_data:
            old.append(menu.invalid_file)
            menu.invalid_file = media.speak(d["invalid_text"], d["voice"], tenant_id)
    elif menu.invalid_file:
        old.append(menu.invalid_file)
        menu.invalid_file = ""
    return old


@require("voice")
def menu_edit(request, pk=None):
    from core.tenancy import current_id
    menu = get_object_or_404(Ivr, pk=pk) if pk else Ivr()
    numbers = list(_voice_numbers())
    if request.method == "POST" and request.POST.get("action") == "delete" and menu.pk:
        title = menu.title
        n = Number.objects.filter(ivr=menu).update(ivr=None)
        files = [menu.greeting_file, menu.invalid_file, *menu.options.values_list("message_file", flat=True)]
        menu.delete()
        for f in files:
            media.remove(f)
        log(request.user, "ivr.delete", None, title=title)
        messages.success(request, f"Deleted {title}." + (f" Its {n} number{'s' if n != 1 else ''} now go straight "
                                                         "to their Client again." if n else ""))
        return redirect("/voice/menus/")
    form = IvrForm(request.POST or None, request.FILES or None, instance=menu)
    rows = _option_rows(menu, request.POST if request.method == "POST" else None)
    picked = ({int(x) for x in request.POST.getlist("numbers") if x.isdigit()} if request.method == "POST"
              else {n.pk for n in numbers if n.ivr_id and n.ivr_id == menu.pk})
    if request.method == "POST":
        problems = _check_rows(rows, menu)
        if form.is_valid() and not problems:
            old = []
            try:
                with transaction.atomic():
                    obj = form.save(commit=False)
                    old += _save_audio(obj, form, current_id())
                    obj.save()
                    form.save_m2m()  # the countries it answers invalid numbers for
                    keep = set()
                    for r in rows:
                        if not r["action"]:
                            continue
                        o = obj.options.filter(key=r["key"]).first() or IvrOption(ivr=obj, key=r["key"])
                        msg_changed = (r["message_text"] != o.message_text or obj.voice != menu.voice
                                       or "voice" in form.changed_data)
                        o.label, o.action = r["label"], r["action"]
                        o.target_client_id = int(r["target_client"]) if r["action"] == IvrOption.OTHER_CLIENT else None
                        o.target_menu_id = int(r["target_menu"]) if r["action"] == IvrOption.MENU else None
                        o.target_address = r["target_address"] if r["action"] == IvrOption.SIP else ""
                        o.target_number = r["target_number"].lstrip("+") if r["action"] == IvrOption.SIP else ""
                        o.max_seconds = int(r["max_seconds"] or 120) if r["action"] == IvrOption.VOICEMAIL else 120
                        if r["action"] in (IvrOption.MESSAGE, IvrOption.VOICEMAIL) and r["message_text"]:
                            if msg_changed or not o.message_file:
                                old.append(o.message_file)
                                o.message_file = media.speak(r["message_text"], obj.voice, current_id())
                            o.message_text = r["message_text"]
                        elif r["action"] not in (IvrOption.MESSAGE, IvrOption.VOICEMAIL):
                            old.append(o.message_file)
                            o.message_text, o.message_file = "", ""
                        else:  # a voicemail with no words before the beep
                            old.append(o.message_file)
                            o.message_text, o.message_file = "", ""
                        o.save()
                        keep.add(r["key"])
                    for o in obj.options.exclude(key__in=keep):
                        old.append(o.message_file)
                        o.delete()
                    ok_numbers = {n.pk for n in numbers}
                    Number.objects.filter(ivr=obj).exclude(pk__in=picked).update(ivr=None)
                    Number.objects.filter(pk__in=picked & ok_numbers).update(ivr=obj)
            except media.AudioProblem as e:
                form.add_error(None, str(e))
            else:
                for f in old:
                    media.remove(f)
                log(request.user, "ivr.save", None, title=obj.title, numbers=len(picked))
                messages.success(request, f"Saved {obj.title}. "
                                 + (f"It answers calls to {len(picked)} number{'s' if len(picked) != 1 else ''} now."
                                    if picked else "Put it on a number below when you're ready."))
                return redirect(f"/voice/menus/{obj.pk}/")
        for p in problems:
            form.add_error(None, p)
    return render(request, "voice/menu_form.html", {
        "form": form, "obj": menu if menu.pk else None, "rows": rows, "numbers": numbers, "picked": picked,
        "actions": IvrOption.ACTIONS, "clients": Account.objects.filter(is_client=True).order_by("title"),
        "menus": Ivr.objects.exclude(pk=menu.pk) if menu.pk else Ivr.objects.all(), "nav": "ivrs",
        "flite": media.flite_available(), "can_edit": can_edit(request.user), "voices": form.fields["voice"].choices,
    })


def _send_file(path, name):
    if not path or not media._inside_media(path):
        raise Http404
    try:
        f = open(path, "rb")
    except OSError:
        raise Http404
    ctype = "audio/mpeg" if path.endswith(".mp3") else "audio/wav"
    return FileResponse(f, content_type=ctype, filename=name)


@require("voice")
def menu_audio(request, pk, which):
    """Play a menu's greeting, wrong-key message or a key's message in the browser."""
    menu = get_object_or_404(Ivr, pk=pk)
    if which == "greeting":
        path = menu.greeting_file
    elif which == "invalid":
        path = menu.invalid_file
    else:
        o = get_object_or_404(IvrOption, ivr=menu, pk=which if which.isdigit() else 0)
        path = o.message_file
    return _send_file(path, f"{menu.title}-{which}{'.mp3' if path.endswith('.mp3') else '.wav'}")


@require("voice")
def voicemail_list(request):
    if request.method == "POST":
        vm = get_object_or_404(Voicemail, pk=request.POST.get("vm"))
        if request.POST.get("action") == "delete":
            media.remove(vm.file)
            vm.delete()
            messages.success(request, "Voicemail deleted.")
        else:
            vm.heard = not vm.heard
            vm.save(update_fields=["heard"])
        return redirect("/voice/voicemail/")
    items = Voicemail.objects.select_related("number", "ivr")[:500]
    return render(request, "voice/voicemail.html", {"items": items, "nav": "voicemail",
                                                    "can_edit": can_edit(request.user)})


@require("voice")
def voicemail_audio(request, pk):
    vm = get_object_or_404(Voicemail, pk=pk)
    stamp = timezone.localtime(vm.created_at).strftime("%Y%m%d-%H%M")
    return _send_file(vm.file, f"voicemail-{stamp}-{vm.caller_id or 'unknown'}.wav")
