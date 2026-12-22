"""Which "Please wait" language a call should hear, from the country of the number dialled.

Pure data plus one lookup, so it can be read without Django. Keys are the library keys in voice/library.py.
Every region phonenumbers knows is covered: countries not listed here speak English on the line (the
library default), which is also what multi-lingual places where English is an official language get.
Where a country's main language has no natural voice yet (Haitian Creole, Dhivehi, Gilbertese ...), the
closest widely understood official language is used instead, noted beside it.
"""

DEFAULT_KEY = "wait-en"

_BY_LANGUAGE = {
    "wait-ar": "AE BH DJ DZ EG EH IQ JO KM KW LB LY MA MR OM PS QA SA SD SY TD TN YE",
    "wait-az": "AZ",
    "wait-bn": "BD",
    "wait-zh": "CN HK MO TW",
    "wait-fr": ("BE BF BI BJ BL CD CF CG CH CI CM GA GF GN GP HT LU MC MF MG ML MQ NC NE PF PM RE RW SC SN "
                "TG WF YT FR"),  # HT: French for Haitian Creole; CM: French-speaking majority
    "wait-de": "AT DE LI",
    "wait-hi": "IN",
    "wait-id": "ID",
    "wait-it": "IT SM VA",
    "wait-ms": "BN MY",
    "wait-fa": "AF IR",  # AF: Dari is Persian
    "wait-pt": "AO CV GQ GW MZ PT ST TL",
    "wait-ptbr": "BR",
    "wait-ru": "BY KG RU TJ TM",
    "wait-si": "LK",
    "wait-es": "ES",
    "wait-es419": "AR BO CL CO CR CU DO EC GT HN MX NI PA PE PR PY SV UY VE",
    "wait-sw": "KE TZ UG",
    "wait-fil": "PH",
    "wait-th": "TH",
    "wait-tr": "TR",
    "wait-ur": "PK",
    "wait-uz": "UZ",
    "wait-vi": "VN",
    "wait-nl": "AW BQ CW NL SR SX",
    "wait-ja": "JP",
    "wait-ko": "KP KR",
    "wait-pl": "PL",
    "wait-uk": "UA",
    "wait-ro": "MD RO",
    "wait-el": "CY GR",
    "wait-he": "IL",
    "wait-kk": "KZ",
    "wait-ne": "NP",
}

BY_REGION = {region: key for key, regions in _BY_LANGUAGE.items() for region in regions.split()}

# Where a second language suits part of the country, a menu can still be set by hand per number.
# Sri Lanka has both Sinhala and Tamil; the existing "Hold - Sri Lanka" menu plays both.


def key_for_region(region):
    return BY_REGION.get((region or "").upper(), DEFAULT_KEY)


def region_for_number(number):
    """ISO region of a dialled number (digits, with or without +), or "" when no country code matches.
    Works on invalid numbers too: only the country code is needed."""
    import phonenumbers
    digits = "".join(ch for ch in str(number or "") if ch.isdigit())
    if digits.startswith("00"):
        digits = digits[2:]
    for size in (1, 2, 3):
        code = digits[:size]
        if not code:
            break
        regions = phonenumbers.region_codes_for_country_code(int(code))
        if regions and regions != ("001",) and "001" not in regions:
            if len(regions) == 1:
                return regions[0]
            try:
                n = phonenumbers.parse("+" + digits, None)
                return phonenumbers.region_code_for_number(n) or regions[0]
            except phonenumbers.NumberParseException:
                return regions[0]
    return ""


def key_for_number(number):
    return key_for_region(region_for_number(number))
