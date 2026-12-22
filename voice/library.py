"""The ready-made IVR library every portal gets.

Pure data on purpose (no Django imports): scripts/make_ivr_library_audio.py reads it to make the audio
with free natural (neural) voices, and the "Make IVR library audio" GitHub job runs that script whenever
this file changes, then commits the MP3s to voice/library_audio/. The switch never makes library audio
itself, so a portal gets its menus even with no internet.

Each portal is given its own copy of every menu (voice.library_setup.ensure_library), so it can rename,
edit or delete them like any menu it made. Deleting one keeps it deleted (Ivr.library_key remembers it).

"Please wait" menus answer the call, say the words, then say them again until the caller hangs up.
DEFAULT is the one picked for new numbers.
"""

WAIT_EN = "Please wait and you will be connected in a moment."

# (key, language shown in the portal, neural voice, words). The key is also the audio file's name.
PLEASE_WAIT = [
    ("wait-en", "English", "en-GB-SoniaNeural", WAIT_EN),
    ("wait-ar", "Arabic", "ar-EG-SalmaNeural", "يرجى الانتظار، سيتم توصيلك خلال لحظات."),
    ("wait-az", "Azerbaijani", "az-AZ-BanuNeural", "Zəhmət olmasa gözləyin, bir azdan sizi birləşdirəcəyik."),
    ("wait-bn", "Bengali", "bn-BD-NabanitaNeural", "অনুগ্রহ করে অপেক্ষা করুন, কিছুক্ষণের মধ্যেই আপনাকে সংযুক্ত করা হবে।"),
    ("wait-zh", "Chinese (Mandarin)", "zh-CN-XiaoxiaoNeural", "请稍候，马上为您接通。"),
    ("wait-fr", "French", "fr-FR-DeniseNeural", "Veuillez patienter, vous allez être mis en relation dans un instant."),
    ("wait-de", "German", "de-DE-KatjaNeural", "Bitte warten Sie, Sie werden in Kürze verbunden."),
    ("wait-hi", "Hindi", "hi-IN-SwaraNeural", "कृपया प्रतीक्षा करें, आपको कुछ ही क्षणों में जोड़ा जाएगा।"),
    ("wait-id", "Indonesian", "id-ID-GadisNeural", "Mohon tunggu, Anda akan segera disambungkan."),
    ("wait-it", "Italian", "it-IT-ElsaNeural", "Attenda, prego. La metteremo in contatto tra un momento."),
    ("wait-ms", "Malay", "ms-MY-YasminNeural", "Sila tunggu, anda akan disambungkan sebentar lagi."),
    ("wait-fa", "Persian", "fa-IR-DilaraNeural", "لطفاً منتظر بمانید، به‌زودی وصل می‌شوید."),
    ("wait-pt", "Portuguese (Portugal, Africa)", "pt-PT-RaquelNeural", "Por favor, aguarde. Será ligado dentro de momentos."),
    ("wait-ptbr", "Portuguese (Brazil)", "pt-BR-FranciscaNeural", "Por favor, aguarde. Você será conectado em instantes."),
    ("wait-ru", "Russian", "ru-RU-SvetlanaNeural", "Пожалуйста, подождите. Сейчас вас соединят."),
    ("wait-si", "Sinhala", "si-LK-ThiliniNeural", "කරුණාකර රැඳී සිටින්න, මොහොතකින් ඔබව සම්බන්ධ කරනු ඇත."),
    ("wait-es", "Spanish", "es-ES-ElviraNeural", "Por favor, espere. Le conectaremos en un momento."),
    ("wait-sw", "Swahili", "sw-KE-ZuriNeural", "Tafadhali subiri, utaunganishwa baada ya muda mfupi."),
    ("wait-fil", "Filipino", "fil-PH-BlessicaNeural", "Pakihintay lang po, ikokonekta ka namin sa ilang sandali."),
    ("wait-ta", "Tamil", "ta-LK-SaranyaNeural", "தயவுசெய்து காத்திருங்கள், சிறிது நேரத்தில் இணைக்கப்படுவீர்கள்."),
    ("wait-th", "Thai", "th-TH-PremwadeeNeural", "กรุณารอสักครู่ เราจะต่อสายให้ท่านในอีกไม่ช้า"),
    ("wait-tr", "Turkish", "tr-TR-EmelNeural", "Lütfen bekleyin, birazdan bağlanacaksınız."),
    ("wait-ur", "Urdu", "ur-PK-UzmaNeural", "براہ کرم انتظار کریں، آپ کو چند لمحوں میں ملا دیا جائے گا۔"),
    ("wait-uz", "Uzbek", "uz-UZ-MadinaNeural", "Iltimos, kuting, sizni hozir ulaymiz."),
    ("wait-vi", "Vietnamese", "vi-VN-HoaiMyNeural", "Vui lòng chờ, chúng tôi sẽ kết nối cho quý khách trong giây lát."),
    ("wait-es419", "Spanish (Latin America)", "es-MX-DaliaNeural", "Por favor, espere. Lo conectaremos en un momento."),
    ("wait-nl", "Dutch", "nl-NL-ColetteNeural", "Een ogenblik geduld alstublieft, u wordt zo meteen doorverbonden."),
    ("wait-ja", "Japanese", "ja-JP-NanamiNeural", "少々お待ちください。まもなくおつなぎします。"),
    ("wait-ko", "Korean", "ko-KR-SunHiNeural", "잠시만 기다려 주십시오. 곧 연결해 드리겠습니다."),
    ("wait-pl", "Polish", "pl-PL-ZofiaNeural", "Proszę czekać, za chwilę nastąpi połączenie."),
    ("wait-uk", "Ukrainian", "uk-UA-PolinaNeural", "Будь ласка, зачекайте. Вас з'єднають за мить."),
    ("wait-ro", "Romanian", "ro-RO-AlinaNeural", "Vă rugăm să așteptați, veți fi conectat în câteva momente."),
    ("wait-el", "Greek", "el-GR-AthinaNeural", "Παρακαλούμε περιμένετε, θα συνδεθείτε σε λίγα λεπτά."),
    ("wait-he", "Hebrew", "he-IL-HilaNeural", "נא להמתין, השיחה תחובר בעוד רגע."),
    ("wait-kk", "Kazakh", "kk-KZ-AigulNeural", "Күте тұрыңыз, сізді қазір қосамыз."),
    ("wait-ne", "Nepali", "ne-NP-HemkalaNeural", "कृपया पर्खनुहोस्, तपाईंलाई केही क्षणमा जोडिनेछ।"),
]

DEFAULT = "wait-en"

EN_VOICE = "en-GB-SoniaNeural"

# Example menus with keys, in English. Clip keys name the audio files for their messages.
EXAMPLES = [
    {
        "key": "example-main",
        "title": "Main menu (example)",
        "greeting": "Thanks for calling. Press 1 to be put through, or press 9 to leave a message.",
        "invalid": "Sorry, that isn't one of the choices.",
        "tries": 3,
        "options": [
            {"key": "1", "label": "Put through", "action": "client"},
            {"key": "9", "label": "Message", "action": "voicemail",
             "clip": "example-main-9", "message": "Please leave your message after the tone."},
            {"key": "none", "label": "", "action": "hangup"},
        ],
    },
    {
        "key": "example-closed",
        "title": "Out of hours (example)",
        "greeting": "Thanks for calling. We're closed right now. Press 1 to leave a message, "
                    "or stay on the line to try to be put through.",
        "invalid": "Sorry, that isn't one of the choices.",
        "tries": 1,
        "options": [
            {"key": "1", "label": "Message", "action": "voicemail",
             "clip": "example-closed-1", "message": "Please leave your message after the tone."},
            {"key": "none", "label": "Try to put through", "action": "client"},
        ],
    },
]


def please_wait_title(language, key):
    return "Please wait (default)" if key == DEFAULT else f"Please wait - {language}"


def clips():
    """Every audio file the library needs: (file key, neural voice, words)."""
    out = [(k, voice, text) for k, _lang, voice, text in PLEASE_WAIT]
    for ex in EXAMPLES:
        out.append((ex["key"], EN_VOICE, ex["greeting"]))
        for o in ex["options"]:
            if o.get("clip"):
                out.append((o["clip"], EN_VOICE, o["message"]))
    out.append(("invalid-en", EN_VOICE, "Sorry, that isn't one of the choices."))
    return out
