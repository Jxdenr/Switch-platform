# Interconnect forms

Two fillable PDFs to email to a new supplier or client. They fill them in with whatever they have
(Adobe Reader, Mac Preview, Chrome, Edge), with no account, and email them back. Every field maps
to something the portal stores, every box has a one-line explanation (also shown on hover), and
usual settings are filled in already.

| File | For |
|---|---|
| `supplier-interconnect-form.pdf` | Suppliers: give us numbers and send us their SMS/calls, and/or deliver our outbound SMS (vendors) |
| `client-interconnect-form.pdf` | Clients: receive SMS/calls on our numbers, and/or send us outbound SMS (wholesale customers) |

## Make the forms

    python3 scripts/interconnect/make_forms.py OUT_DIR --company "Our Company Ltd"

Edit `spec.py` to change a question. Countries and currencies come from `seed_lookups.py`, so the
forms always list exactly what the switch knows. Our IP and ports are at the top of `spec.py`.

## Load a returned form

    python3 scripts/interconnect/to_import.py returned.pdf

This writes `returned-import.xlsx` for **Portal > Import data**:

- **Check first**: anything missing or wrong in the form (no company name, password over 8 characters...).
- The usual import sheets (company, SMPP logins, connections we make, web addresses, billing groups).
  SMPP logins we give them get a made-up user name and an 8-character password.
- **Set up by hand**: what the import can't take yet (voice IPs, bank details, second contact, SMPP
  number types, API keys, alerts URL), with where to enter each one, plus the login details to send them.

Their number list and price list come as separate files: upload those to Import data as they are.
