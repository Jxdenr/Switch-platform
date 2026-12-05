"""SMS alphabet: text in the standard GSM alphabet goes as standard SMS (160 characters), and
incoming data_coding 0 is read right whether the sender meant GSM or ASCII."""
from django.test import SimpleTestCase

from sms import gsm7
from sms.smpp_server import decode_text
from wholesale.api import part_text, split


class Alphabet(SimpleTestCase):
    def test_round_trip_of_every_gsm_character(self):
        text = gsm7.BASIC.replace("\x1b", "") + "".join(gsm7.EXTENSION)
        self.assertTrue(gsm7.is_gsm(text))
        self.assertEqual(gsm7.decode(gsm7.encode(text)), text)

    def test_common_symbols_and_accents_are_standard_sms(self):
        for text in ("Pay £5", "info@shop.com", "$10 off", "my_code", "€3", "Café crème", "Año"):
            self.assertTrue(gsm7.is_gsm(text), text)
        for text in ("Hi 👋", "مرحبا", "Ł", "ç"):  # lower-case ç is not in the GSM alphabet
            self.assertFalse(gsm7.is_gsm(text), text)

    def test_incoming_default_alphabet_read_either_way(self):
        self.assertEqual(decode_text(gsm7.encode("Code 1234 @ £5 €"), 0, 0), "Code 1234 @ £5 €")
        self.assertEqual(decode_text(b"Mail user@x.com, $5_", 0, 0), "Mail user@x.com, $5_")  # ASCII sender
        self.assertEqual(decode_text("Café".encode("latin-1"), 0, 0), "Café")  # Latin-1 sender
        self.assertEqual(decode_text("Café".encode("latin-1"), 3, 0), "Café")


class ApiSplit(SimpleTestCase):
    def test_pound_and_at_stay_in_one_standard_sms(self):
        text = "Your code is 123456. Pay £5 at shop@example.com. " * 3
        text = text[:160]
        parts = split(text)
        self.assertEqual(len(parts), 1)
        self.assertEqual(parts[0][0], 0)  # data_coding 0: standard SMS, not Unicode

    def test_long_gsm_text_uses_153_per_part_and_keeps_euro_whole(self):
        text = "a" * 152 + "€" + "b" * 10  # € takes two characters and must not be cut in half
        parts = split(text)
        self.assertEqual(len(parts), 2)
        self.assertEqual(part_text(0, parts[0][2]), "a" * 152)
        self.assertEqual(part_text(0, parts[1][2]), "€" + "b" * 10)

    def test_unicode_still_used_when_needed_and_emoji_never_cut(self):
        text = "x" * 66 + "👋" + "y" * 10
        parts = split(text)
        self.assertEqual(parts[0][0], 8)
        self.assertEqual("".join(part_text(8, p[2]) for p in parts), text)
