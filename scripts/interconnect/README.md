# Interconnect forms

One-page Word forms (make_docx.py; PDF version: make_forms.py) to email to a new supplier or client: company name, billing and technical
contacts, and the SMPP bind details. They fill them in with Adobe Reader, Mac Preview, Chrome or
Edge (no account needed) and email them back.

- `supplier-interconnect-form.pdf`: their SMPP server we connect to (IP/host, port, System ID,
  password, system type, bind type, max TPS). They must allow our IP 15.235.120.18.
- `client-interconnect-form.pdf`: the IPs they connect to us from, and their max TPS. We send
  them a System ID and password.

Make them:

    python3 scripts/interconnect/make_forms.py OUT_DIR --company Konektatel --billing "Name|email|phone" --noc "Name|email|phone"

Load a returned form:

    python3 scripts/interconnect/to_import.py returned.pdf [--vendor] [--outbound]

`--vendor` means the supplier's bind carries our outbound SMS (the default is SMS for our numbers).
`--outbound` means the client sends us SMS (the default is receiving SMS on our numbers). This
writes `returned-import.xlsx` for **Portal > Import data**, with a "Check first" sheet for problems
and a "Set up by hand" sheet (technical contact, TPS, and the login to send a client).
