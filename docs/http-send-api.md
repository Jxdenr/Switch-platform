# HTTP send API (wholesale Suppliers)

For Suppliers who send us SMS over HTTP instead of SMPP. Each HTTP key is made on the account's Wholesale tab
(HTTP keys) and has its own messages-per-second limit, test mode and receipt URL.

## Sending

`POST /api/wholesale/send/` with the key in the `X-Api-Key` header, and `to`, `from`, `text` as a form or as one
JSON object (`Content-Type: application/json`).

```
curl https://<switch>/api/wholesale/send/ \
  -H "X-Api-Key: $KEY" -H "Idempotency-Key: order-81234-sms-1" \
  -d to=447700900123 -d from=MyBank -d text="Your code is 4821"
```

```
curl https://<switch>/api/wholesale/send/ \
  -H "X-Api-Key: $KEY" -H "Idempotency-Key: order-81234-sms-1" \
  -H "Content-Type: application/json" \
  -d '{"to": "447700900123", "from": "MyBank", "text": "Your code is 4821"}'
```

Accepted: `200 {"status": "accepted", "ids": ["…"]}` (one id per part of a long SMS). Receipts are POSTed to
the key's DLR callback URL with `id, status, err, to, from, done_at, test`.

## Retries and duplicates

Networks drop answers. If you didn't get an answer, you can't tell whether we took the message, so send an
**`Idempotency-Key`** header with every message and retry with the **same** key:

- Use a new key for each new message (1 to 64 printable characters, for example your own message id).
  Reuse a key only to retry that same message (same `to`, `from` and `text`).
- If we already accepted it, a retry with the same key gets the **same answer and ids** again for 24 hours,
  and nothing is sent or charged twice.
- The same key with a different message is refused with `409`.
- A refused message (any answer that isn't 200) frees its key, so the retry is a fresh try.

What each answer means:

| Answer | Meaning | What to do |
| --- | --- | --- |
| `200` | Accepted | Done. Don't retry. |
| `400` | Send one recipient per request and a `from` of at most 20 characters (the SMPP limit). In JSON, `to` and `from` must be strings or whole numbers and `text` or `message` must be a string. Also check the number, JSON syntax and Idempotency-Key. | Fix it. Retrying the same request gets the same answer. |
| `402` | Not enough balance or credit | Top up first, then retry. |
| `403` | Wrong key, key switched off, or this IP isn't allowed on the key | Fix the key or IP. Don't retry as is. |
| `409` | That Idempotency-Key was already used for a different message | Use a new key for the new message. |
| `422` | Refused by a sending rule (for example no route or blocked) | Don't retry as is. The error says why. |
| `429` | "throttled: over your messages per second" | Wait about a second and retry with the same key. Long SMS use one unit of the limit per part. |
| `429` | A daily or monthly cap on the account was reached | Don't retry until the cap resets or is raised. |
| `503` / no answer / timeout | We're busy or the answer was lost | Retry with the **same** key, waiting a little longer each time (1 s, 2 s, 4 s…). |

The per-second limit is shared by all of our servers (#362), so sending in parallel doesn't go faster than
the key's limit; spread messages out instead.
