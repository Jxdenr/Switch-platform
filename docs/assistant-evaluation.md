# Router Bot evaluation

Run `python manage.py assistant_eval` on a local copy with a local database.
The command creates and removes a uniquely named Django test database and fills
it with `demo_data`. It runs 21 fixed questions through the normal answer and
lookup path with a scripted API. The table reports lookup matches, call counts,
tokens, cache read and write tokens, and elapsed time. Scripted timings and token counts do not measure model
performance.

The default test `python manage.py test tests.test_assistant_eval` runs the
same offline baseline in CI. It checks lookup availability, successful results,
portal isolation, fixture values, planning arguments and the scripted answer format.

`--live-api` explicitly opts into real model requests and may incur API charges.
Use it only on an authorized local copy with synthetic data and configured API
credentials. It reports model call counts, tokens and elapsed time. No live API
calls are needed for CI. The evaluation restricts the model to read-only lookups.
