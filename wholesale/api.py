"""HTTP API for wholesale customers who don't use SMPP.

POST /api/wholesale/send/  (header X-Api-Key, or key=)
  to, from, text            required. Send them as a form or as a JSON object
                            (Content-Type: application/json).
  Text in the standard SMS alphabet (GSM 03.38: letters, digits, @ £ $ € _ é è and so on) goes as
  standard SMS, 160 characters, or 153 per part when longer. Anything else (emoji, Arabic, Chinese...)
  goes as Unicode: 70 characters, or 67 per part.
Answers {"status": "accepted", "ids": [...]} or {"status": "error", "error": "..."}.
Receipts are POSTed to the key's DLR callback URL: id, status, err, to, from, done_at, test.
"""
import hashlib
import json
import random
import time

from datetime import timedelta

from django.db import DatabaseError, transaction
from django.db.models import Max
from django.http import HttpResponse, JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from core.access import machine_endpoint
from core.security import client_ip as _client_ip
from sms import gsm7
from . import engine
from core.tenancy import use_tenant
from .models import ApiKey, ApiThrottle, Customer, OutboundMessage, SendReplay

def _throttled(key, parts=1):
    """Reserve the entire request. Only a full bucket can borrow for a long SMS.

    The bucket is one database row per key, locked while it is refilled and charged, so every web process
    and thread shares it (#362). It used to live in each process's memory, which gave a key up to one full
    bucket per gunicorn worker. Raises DatabaseError if the row can't be used; the caller answers 503."""
    capacity = float(key.tps)
    if capacity <= 0:
        return True
    now = time.monotonic()
    with transaction.atomic():
        row, _ = ApiThrottle.objects.select_for_update().get_or_create(
            key_id=key.pk, defaults={"tokens": capacity, "at": now})
        tokens = min(capacity, row.tokens + max(0.0, now - row.at) * capacity)
        refused = tokens < min(parts, capacity)
        row.tokens, row.at = (tokens if refused else tokens - parts), now
        row.save(update_fields=["tokens", "at"])
    return refused


def _gsm_chunks(text, size):
    """GSM text -> encoded parts of at most `size` septets, never cutting a two-septet character."""
    chunks, cur = [], b""
    for c in text:
        enc = gsm7.encode(c)
        if len(cur) + len(enc) > size:
            chunks.append(cur)
            cur = b""
        cur += enc
    return chunks + [cur] if cur else chunks


class TooManyParts(ValueError):
    """The concatenated SMS header has only one byte for the part count."""


def split(text):
    """[(data_coding, esm_class, payload bytes, (ref, num, total) or None)]"""
    if gsm7.is_gsm(text):
        coding, raw = 0, gsm7.encode(text)
        if len(raw) <= 160:
            return [(0, 0, raw, None)]
        chunks = _gsm_chunks(text, 153)
    else:
        coding, raw = 8, text.encode("utf-16-be")
        if len(raw) <= 140:
            return [(8, 0, raw, None)]
        # 134 bytes = 67 characters; never cut an emoji's surrogate pair in half.
        chunks, cur = [], b""
        for c in text:
            enc = c.encode("utf-16-be")
            if len(cur) + len(enc) > 134:
                chunks.append(cur)
                cur = b""
            cur += enc
        chunks.append(cur)
    if len(chunks) > 255:
        raise TooManyParts("Text too long: at most 255 parts")
    ref = random.randint(0, 255)
    return [(coding, 0x40, bytes([5, 0, 3, ref, len(chunks), n + 1]) + c, (ref, n + 1, len(chunks)))
            for n, c in enumerate(chunks)]


def part_text(coding, payload):
    """The readable text of one part (after its 6-byte header), for the message list."""
    body = payload[6:]
    return body.decode("utf-16-be", "replace") if coding == 8 else gsm7.decode(body)


ERRORS = {engine.RINVDSTADR: 400, engine.RINVSRCADR: 400, engine.RSUBMITFAIL: 422,
          engine.RTHROTTLED: 429}  # daily / monthly caps, as SMPP answers ESME_RTHROTTLED


@machine_endpoint
@csrf_exempt
@require_POST
def send(request):
    p = request.POST
    fields = ("to", "from", "text", "message")
    repeated = [f for f in fields if len(request.POST.getlist(f)) > 1]
    if request.content_type == "application/json":
        try:
            body = json.loads(request.body or b"{}")
        except ValueError:
            return JsonResponse({"status": "error", "error": "The body isn't valid JSON"}, status=400)
        if not isinstance(body, dict):
            return JsonResponse({"status": "error", "error": "Send one JSON object: {\"to\": ..., \"from\": ..., \"text\": ...}"}, status=400)
        p = body
        repeated = [f for f in fields if isinstance(p.get(f), (list, tuple))]
        for name in ("key", "idempotency_key"):
            if p.get(name) is not None:
                p[name] = str(p[name])
    key = ApiKey.objects.select_related("account").filter(
        key=request.headers.get("X-Api-Key") or (p.get("key") or ""), enabled=True).first()
    if not key:
        return JsonResponse({"status": "error", "error": "invalid key"}, status=403)
    if not key.allows(_client_ip(request)):
        return JsonResponse({"status": "error", "error": "IP not allowed"}, status=403)
    if repeated:
        # Only one would be sent (the last), and the customer would think all were (#392).
        f = repeated[0]
        n = len(p[f]) if request.content_type == "application/json" else len(request.POST.getlist(f))
        return JsonResponse({"status": "error", "error": f"Send one recipient per request: `{f}` was given {n} times",
                             "ids": []}, status=400)
    if request.content_type == "application/json":
        for field in fields:
            if field not in p:
                continue
            address = field in ("to", "from")
            # bool is a subclass of int, but is not a phone number.
            if isinstance(p[field], str) or (address and type(p[field]) is int):
                continue
            expected = "text or a number" if address else "text"
            return JsonResponse({"status": "error", "error": f"`{field}` must be {expected}", "ids": []},
                                status=400)
    to, frm = str(p.get("to", "")), str(p.get("from", ""))
    text = p.get("text") or p.get("message", "")
    if len(frm) > 20:
        return JsonResponse({"status": "error", "error": "`from` is too long: at most 20 characters",
                             "ids": []}, status=400)
    token = request.headers.get("Idempotency-Key", p.get("idempotency_key"))
    if token is None:
        return _submit(key, to, frm, text)
    if not token or len(token) > 64 or not token.isprintable():
        return JsonResponse({"status": "error", "error": "Idempotency-Key must be 1 to 64 printable characters"},
                            status=400)

    fingerprint = hashlib.sha256(json.dumps([to, frm, text]).encode()).hexdigest()
    # The unique insert serializes first use. A competing insert waits for commit,
    # then get_or_create re-reads the winner under the same row lock.
    with use_tenant(key.account.tenant_id), transaction.atomic():
        replay, created = SendReplay.objects.select_for_update().get_or_create(
            account_id=key.account_id, test_mode=key.test_mode, token=token,
            defaults={"expires_at": timezone.now()})
        if not created and replay.expires_at > timezone.now():
            if replay.fingerprint != fingerprint:
                return JsonResponse({"status": "error", "error": "Idempotency-Key already used for a different message"},
                                    status=409)
            return HttpResponse(replay.answer, content_type="application/json")

        response = _submit(key, to, frm, text)
        if response.status_code != 200:
            # Preserve refusal audit rows but release the key for another attempt.
            replay.delete()
            return response
        replay.fingerprint = fingerprint
        replay.answer = response.content.decode()
        replay.expires_at = timezone.now() + timedelta(hours=24)
        replay.save(update_fields=["fingerprint", "answer", "expires_at"])
        # Amortize expiry cleanup without waiting on another in-flight retry.
        if replay.pk % 32 == 0:
            expired = list(SendReplay.objects.select_for_update(skip_locked=True)
                           .filter(expires_at__lte=timezone.now()).order_by("expires_at")
                           .values_list("pk", flat=True)[:128])
            SendReplay.objects.filter(pk__in=expired).delete()
        return response


def _submit(key, to, frm, text):
    if not to or not text:
        return JsonResponse({"status": "error", "error": "to and text are required"}, status=400)
    try:
        parts = split(text)
    except UnicodeEncodeError:
        return JsonResponse({"status": "error", "error": "text has characters that can't be sent"}, status=400)
    except TooManyParts as exc:
        return JsonResponse({"status": "error", "error": str(exc)}, status=400)
    try:
        throttled = _throttled(key, len(parts))
    except DatabaseError:
        # Never send unthrottled: the caller can try again in a moment.
        return JsonResponse({"status": "error", "error": "busy: try again in a moment"}, status=503)
    if throttled:
        return JsonResponse({"status": "error", "error": "throttled: over your messages per second"}, status=429)
    if len(parts) == 1:
        return _send_parts(key, parts, to, frm, text)

    # The router must never see a prefix of a multipart request. Serialize cap
    # checks for this account and let accept() apply the normal per-part rules.
    with use_tenant(key.account.tenant_id), transaction.atomic():
        Customer.objects.select_for_update().filter(account_id=key.account_id).first()
        parts = _distinct_reference(key, frm, to, parts)
        try:
            with transaction.atomic():
                return _send_parts(key, parts, to, frm, text, multipart=True)
        except _PartRefused as exc:
            # The savepoint removed all accepted parts and the refusal audit row.
            # Restore only the refusal and its original limit notification.
            result = exc.result
            if result.message is not None:
                result.message.save(force_insert=True)
                if result.limit_key:
                    engine._limit(result, result.limit_key)
            return _refusal(result)


def _distinct_reference(key, sender, destination, parts):
    """Called under the customer row lock, before any part is accepted."""
    recent = (OutboundMessage.objects.filter(
        customer_id=key.account_id, source=sender, destination=engine.normalise(destination),
        created_at__gte=timezone.now() - timedelta(hours=24), part_ref__lte=255,
    ).exclude(status=OutboundMessage.REFUSED).order_by().values("part_ref")
              .annotate(latest=Max("created_at")).order_by("latest", "part_ref"))
    used = {row["part_ref"]: None for row in recent}
    original = parts[0][3][0]
    if original not in used:
        return parts
    # The 8-bit namespace is finite. Reuse the oldest only when all are occupied.
    ref = next(((original + i) % 256 for i in range(1, 256)
                if (original + i) % 256 not in used), next(iter(used)))
    return [(coding, esm, payload[:3] + bytes([ref]) + payload[4:], (ref, udh[1], udh[2]))
            for coding, esm, payload, udh in parts]


class _PartRefused(Exception):
    def __init__(self, result):
        self.result = result


def _refusal(res):
    return JsonResponse({"status": "error", "error": res.reason, "ids": []},
                        status=402 if "credit" in res.reason else ERRORS.get(res.status, 422))


def _send_parts(key, parts, to, frm, text, multipart=False):
    ids = []
    for coding, esm, payload, udh in parts:
        fields = dict(source=frm, destination=to, esm_class=esm, data_coding=coding, payload=payload,
                      body=text if not udh else part_text(coding, payload),
                      part_ref=udh[0] if udh else None, part_num=udh[1] if udh else None,
                      part_total=udh[2] if udh else None)
        res = engine.accept(key.account, fields, api_key=key)
        if res.status != engine.ROK:
            if multipart:
                raise _PartRefused(res)
            return _refusal(res)
        if res.message.test:
            engine.simulate_test(res.message)
        ids.append(res.message.message_id)
    ApiKey.objects.filter(pk=key.pk).update(last_used=timezone.now())
    return JsonResponse({"status": "accepted", "ids": ids})
