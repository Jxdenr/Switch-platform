"""The GSM 03.38 default alphabet: the character set of a standard 160-character SMS.

SMPP data_coding 0 means "the SMSC's default alphabet", which is GSM 03.38 sent one character per
byte (unpacked). It covers more than plain ASCII: @ £ $ ¥ è é ù ì ò Ç Ø ø Å å Δ _ Φ Γ Λ Ω Π Ψ Σ Θ Ξ
Æ æ ß É ¤ ¡ Ä Ö Ñ Ü § ¿ ä ö ñ ü à, plus { } [ ] ~ \\ ^ | € from the extension table, which take two
characters each. Text outside it has to go as Unicode (UCS-2), which fits only 70 characters.
"""

BASIC = ("@£$¥èéùìòÇ\nØø\rÅåΔ_ΦΓΛΩΠΨΣΘΞ\x1bÆæßÉ !\"#¤%&'()*+,-./0123456789:;<=>?"
         "¡ABCDEFGHIJKLMNOPQRSTUVWXYZÄÖÑÜ§¿abcdefghijklmnopqrstuvwxyzäöñüà")
EXTENSION = {"\f": 0x0A, "^": 0x14, "{": 0x28, "}": 0x29, "\\": 0x2F, "[": 0x3C, "~": 0x3D, "]": 0x3E,
             "|": 0x40, "€": 0x65}
ESC = 0x1B

_TO_BYTE = {ch: i for i, ch in enumerate(BASIC) if i != ESC}
_EXT_FROM_BYTE = {v: k for k, v in EXTENSION.items()}
assert len(BASIC) == 128


def is_gsm(text):
    """True if every character fits a standard SMS."""
    return all(c in _TO_BYTE or c in EXTENSION for c in text)


def encode(text):
    """Text -> GSM 03.38 bytes, one septet per byte (unpacked, as SMPP carries it)."""
    out = bytearray()
    for c in text:
        if c in _TO_BYTE:
            out.append(_TO_BYTE[c])
        elif c in EXTENSION:
            out += bytes([ESC, EXTENSION[c]])
        else:
            out.append(_TO_BYTE["?"])
    return bytes(out)


def decode(raw):
    out, i = [], 0
    while i < len(raw):
        b = raw[i] & 0x7F
        if b == ESC and i + 1 < len(raw):
            i += 1
            out.append(_EXT_FROM_BYTE.get(raw[i] & 0x7F, " "))
        else:
            out.append(BASIC[b])
        i += 1
    return "".join(out)


def looks_like_gsm(raw):
    """Senders disagree on what data_coding 0 means: most send GSM 03.38, some send ASCII/Latin-1.
    The two only differ visibly in characters GSM keeps below 32 (@ £ $ _ è é…, and the escape for
    € [ ] { }), which ASCII text never contains apart from line breaks, and in bytes over 127, which
    GSM never uses. So: control bytes and nothing over 127 means GSM."""
    if any(b > 0x7F for b in raw):
        return False
    return any(b < 0x20 and b not in (0x0A, 0x0D) for b in raw)


def decode_default(raw):
    """Decode a data_coding 0 message, whichever way the sender meant it."""
    return decode(raw) if looks_like_gsm(raw) else raw.decode("latin-1")
