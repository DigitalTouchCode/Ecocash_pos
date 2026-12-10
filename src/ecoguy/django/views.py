import hashlib
import json
import time

from django.core.cache import cache
from django.http import HttpResponse, JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from . import conf
from .models import CallbackReceipt, Merchant, Transaction
from .services import PaymentService


@csrf_exempt
@require_POST
def callback(request, merchant_id):
    try:
        merchant = Merchant.objects.get(pk=merchant_id, is_active=True)
    except (Merchant.DoesNotExist, ValueError):
        return HttpResponse(status=404)
    max_bytes = int(conf.get("CALLBACK_MAX_BODY_BYTES"))
    raw_body = request.body or b"{}"
    if len(raw_body) > max_bytes:
        return HttpResponse(status=413)

    # Use the socket peer address, not X-Forwarded-For, which is client-controlled
    # unless a trusted proxy has explicitly normalized it.
    remote_addr = request.META.get("REMOTE_ADDR", "")[:64]
    limit = int(conf.get("CALLBACK_RATE_LIMIT"))
    if limit > 0:
        bucket = int(time.time() // 60)
        key_material = f"{merchant.pk}:{remote_addr}:{bucket}".encode()
        key = "ecocash-callback:" + hashlib.sha256(key_material).hexdigest()
        try:
            cache.add(key, 0, timeout=61)
            count = cache.incr(key)
            if count > limit:
                return HttpResponse(status=429)
        except Exception:
            # Cache failure must not prevent the payment provider from delivering
            # a callback; deploy a shared cache to enforce limits across workers.
            pass

    try:
        body = json.loads(raw_body)
    except (ValueError, UnicodeDecodeError):
        return JsonResponse({"ok": False, "error": "invalid_json"}, status=400)
    if not isinstance(body, dict):
        return JsonResponse({"ok": False, "error": "invalid_payload"}, status=400)

    verifier = conf.resolve(conf.get("CALLBACK_VERIFIER"))
    verified = bool(verifier(request, merchant)) if verifier else False
    correlator = str(body.get("clientCorrelator") or "")[:100]
    txn = Transaction.objects.filter(merchant=merchant, correlator=correlator).first() if correlator else None
    CallbackReceipt.objects.create(
        merchant=merchant, transaction=txn, body=body if isinstance(body, dict) else {},
        remote_addr=remote_addr, verified=verified,
    )
    if txn:
        PaymentService(merchant).refresh(txn)
    return JsonResponse({"ok": True})
