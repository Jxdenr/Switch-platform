# Email

Everything the platform emails goes through one place, `emails/sender.py`:

| Email | When |
|---|---|
| Invoices and statements | Monthly (`send_statements --loop`, hourly check) and the "Email now" button |
| Login invites | New owner / team / client login, "Resend invite" |
| Password resets | "Forgotten your password?" on the sign-in page |
| Alerts | Anything that calls `emails.sender.send(EmailLog.ALERT, ...)` (bind-down alerts use this) |
| Test email | Master admin, Portals, Email, or `manage.py send_test_email you@example.com` |

Every attempt is recorded (who it went to, subject, sent / failed / email off, the error). The
master admin sees them at `/platform/email/`, and the Email button on the Portals page shows
"(off)" or "(N failed)" when something is wrong. An invoice is only marked sent when the provider
accepted it; otherwise it keeps the error and the next hourly run tries again.

## Turning it on

Set these in the server's `.env` (never in the repo), then redeploy:

```
EMAIL_PROVIDER=postmark            # or resend, or smtp, or off
EMAIL_API_KEY=...                  # Postmark: Server API token. Resend: API key (re_...)
DEFAULT_FROM_EMAIL=Konektatel <billing@yourdomain.com>
```

That's all for Postmark and Resend: the mail server, port and username are filled in.
For any other service (Brevo, Amazon SES, Mailgun, Gmail...), use `EMAIL_PROVIDER=smtp` and set
`EMAIL_HOST`, `EMAIL_PORT`, `EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD`. Any of those can also
override the Postmark/Resend defaults, for example `EMAIL_PORT=2525` (Postmark) or `2587`
(Resend) if the host blocks port 587. For port 465 set `EMAIL_USE_SSL=1`.

Then send a test from `/platform/email/`, or on the server:

```
docker compose exec web python manage.py send_test_email you@example.com
```

## The domain (needed before customers get email)

The "from" address must be on a domain you own, and that domain needs DNS records from the
provider, or mail goes to spam or is refused. The free OVH name (`vps-ace8eca2.vps.ovh.ca`)
can't be used: you can't add records to it. Gmail/Outlook "from" addresses don't work through a
sending service either.

When you have a domain, add the domain in the provider's dashboard and copy the records it shows
into your domain's DNS:

| Record | Type | What it does |
|---|---|---|
| DKIM | TXT (Postmark) or TXT/CNAME (Resend) | Signs each email so inboxes know it really came from you |
| Return-Path / bounce | CNAME (Postmark) or MX + TXT on a `send.` subdomain (Resend) | Lets bounces come back to the provider, and makes SPF pass |
| DMARC | TXT on `_dmarc`, start with `v=DMARC1; p=none;` | Tells inboxes what to do with mail that fails the checks; required by Gmail and Yahoo for bulk senders |

Copy the exact names and values from the provider's screen; they're unique to your account.
Then press "Verify" in the provider's dashboard, set `DEFAULT_FROM_EMAIL` to an address on that
domain, redeploy, and send a test.
