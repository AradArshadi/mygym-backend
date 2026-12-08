import hashlib
import json
from datetime import timedelta

from django.db import connection
from django.utils import timezone

from .models import IdempotencyRecord

NORMALIZER = 'jcc-norm-1'
RECEIPT_LIFETIME = timedelta(days=30)


class IdempotencyConflict(Exception):
    pass


def canonical_json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False).encode('utf-8')


def fingerprint(value):
    return hashlib.sha256(canonical_json(value)).hexdigest()


def set_command_lock_timeout():
    if connection.vendor == 'postgresql':
        with connection.cursor() as cursor:
            cursor.execute("SET LOCAL lock_timeout = '5s'")


def execute_once(preference, *, key, method, route, tag, body, execute):
    """Call under the account-generation lock and after ownership checks."""
    digest = fingerprint({
        'method': method, 'route': route, 'generation': str(preference.data_generation),
        'body': body, 'if_match': tag,
    })
    receipts = IdempotencyRecord.objects.filter(actor_id=preference.user_id, key=key)
    receipt = receipts.first()
    if receipt and receipt.expires_at > timezone.now() and receipt.generation == preference.data_generation:
        if receipt.normalizer_version != NORMALIZER or receipt.fingerprint != digest:
            raise IdempotencyConflict
        headers = {**receipt.stable_headers, 'Idempotency-Replayed': 'true'}
        return receipt.response_status, bytes(receipt.response_body), headers
    if receipt:
        receipts.delete()
    status, payload, headers = execute()
    content = canonical_json(payload)
    now = timezone.now()
    IdempotencyRecord.objects.create(
        actor_id=preference.user_id, key=key, generation=preference.data_generation,
        normalizer_version=NORMALIZER, fingerprint=digest, method=method, route=route, conditional_tag=tag,
        response_status=status, response_body=content, stable_headers=headers,
        committed_at=now, expires_at=now + RECEIPT_LIFETIME,
    )
    return status, content, headers


def purge_expired_receipts():
    return IdempotencyRecord.objects.filter(expires_at__lte=timezone.now()).delete()[0]
