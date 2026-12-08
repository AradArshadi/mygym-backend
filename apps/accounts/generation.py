from contextlib import contextmanager
from uuid import UUID, uuid4

from django.db import transaction

from .models import AthletePreference, IdempotencyRecord, User


class GenerationRejected(Exception):
    def __init__(self, code):
        self.code = code


def _lock_preference(actor_id):
    preference = AthletePreference.objects.select_for_update().filter(user_id=actor_id).first()
    if preference is None:
        raise GenerationRejected('authentication_required')
    return preference


@contextmanager
def account_write(actor_id, generation):
    """Acquire before checking receipts, taking domain locks or writing v2 data."""
    try:
        submitted = UUID(generation)
        if submitted.version != 4 or str(submitted) != generation:
            raise ValueError
    except (ValueError, TypeError, AttributeError) as error:
        raise GenerationRejected('validation_error') from error
    with transaction.atomic():
        preference = _lock_preference(actor_id)
        if not User.objects.filter(pk=actor_id, is_active=True).exists():
            raise GenerationRejected('authentication_required')
        if preference.data_generation != submitted or preference.write_blocked:
            raise GenerationRejected('data_generation_changed')
        yield preference


@contextmanager
def rotate_generation(actor_id):
    """Internal reset boundary. The caller must reconcile affected data inside this transaction."""
    with transaction.atomic():
        preference = _lock_preference(actor_id)
        if preference.revision == 2**53 - 1:
            raise GenerationRejected('invalid_state')
        preference.data_generation = uuid4()
        preference.revision += 1
        preference.save(update_fields=['data_generation', 'revision', 'updated_at'])
        IdempotencyRecord.objects.filter(actor_id=actor_id).delete()
        yield preference
