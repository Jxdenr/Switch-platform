# Protocol: Invalid-number test calls (voice)

**Status:** decided by Jaden, 22 Dec 2026. Replaces the 21 Dec "on hold" rule and draft PR 301's
no-answer version. Change these rules only after Jaden decides, and update this file in the same PR.

## Why it exists

Core Telecom (and any Supplier who works the same way) makes its own internal test calls for billing
reconciliation, route quality and other checks. It sends them **only to invalid numbers**, so everyone can
tell they are tests. We connect them so both sides get answered calls to compare CDRs against.

## What counts as invalid

`voice/validity.py`: the country code doesn't exist, the length is wrong for the country, or the length is
right but no operator range starts that way (Google's numbering-plan data, `phonenumbers`). Numbering plans
newer than that library are listed in `NEWER_PLANS` and count as valid (Gambia's 9-digit mobiles, Sept 2026).
Keep the library current: an old copy calls good numbers invalid.

**Which country an invalid number belongs to** (`validity.shared_code_region`): its country code, and
where countries share a code (+1, +7, +44, +262, +358 ...) the country whose leading digits match (+1 242
Bahamas, +1 758 St Lucia, +7 7 Kazakhstan). When none match, the code's main country (US for +1, RU for
+7, GB for +44). That country picks both the menu and the rate.

## The rules

1. **Per Supplier, off by default.** Account setting "Connect calls to invalid numbers (test calls)"
   (`Account.voice_invalid_ivr`). On only for Suppliers who have confirmed they test this way (Core).
2. **Matched by origination IP**, like every Supplier call. Calls from unknown IPs are never answered.
3. **Valid numbers that aren't ours are unchanged:** sent back with the Supplier's code (503 for Core),
   or carried on if carry-on is switched on.
4. **Answered with Please wait in the destination's language.** Order: an IVR ticked "Use for invalid
   numbers" for that country, then one ticked with no countries, then the portal's ready-made Please wait
   for the country's language (`voice/country_language.py`, every country covered), then the English one.
   No menu at all: sent back as before.
5. **The caller decides how long the call lasts.** The message repeats until the Supplier's side hangs up.
   Varied durations and ACD come from the Supplier's test system, which is what makes reconciliation work.
6. **Never pick call lengths on our side.** No random or varied hang-up timers. The only timer is the
   fixed safety cap "Longest call to an invalid number" (`voice_invalid_max_seconds`, Core: 748 seconds = 12 min 28 s),
   else the platform ceiling. A terminating switch that chooses varied lengths on answered calls looks like
   faked traffic to carriers' fraud systems.
7. **Billed to the Supplier only:** Money in per second (1/1) from their Calls rate card for the
   destination country. No Client, no Money out. **No rate, no answer** (#343, 22 Dec 2026): a country code
   that doesn't exist, or a country not on the Supplier's Calls rate card, is sent back like any number
   that isn't ours (their send-back code, e.g. 503 + Q.850 34), never answered for free.
8. **Every call is tagged Invalid** with the reason (`Call.invalid_reason`, service "Invalid number"):
   Call records filter "Invalid numbers" and CSV export, so they can be listed separately.
9. **Holds one of the Supplier's channels** ("Max calls at once") and counts toward their CPS limit.

## Where it lives

| Piece | File |
|---|---|
| Is it invalid? | `voice/validity.py` |
| Country to language | `voice/country_language.py`, voices in `voice/library.py` |
| Call setup decision | `voice/routing.py` `_invalid_number`, `language_menu`, `invalid_menu` |
| Switch actions (answer, cap, play) | `voice/ivr.py` `invalid_actions`, called from `voice/dialplan.py` |
| Billing and the Invalid tag | `voice/billing.py` `_invalid` |
| Tests | `tests/test_invalid_numbers.py`; real SIP call 3c in `scripts/voice-test-call.sh` |
