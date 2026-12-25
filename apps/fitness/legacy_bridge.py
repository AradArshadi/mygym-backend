from django.conf import settings
from django.db import transaction
from django.utils import timezone

from apps.accounts.models import AthletePreference

from .models import ActivityRecord, LegacyActivityLink, WorkoutLog


EVIDENCE = {
    'LEGACY_UNVERIFIED': 'UNCLASSIFIED',
    'V1_EXPLICIT_EXERCISE': 'EXERCISE',
    'VERIFIED_ATTENDANCE': 'ATTENDANCE_ONLY',
}


class LegacyWriteBlocked(Exception):
    pass


def legacy_fields(workout, evidence):
    return {
        'owner_id': workout.user_id, 'source': 'LEGACY', 'start_at': workout.logged_at,
        'duration_seconds': workout.duration_minutes * 60, 'title': workout.title,
        'notes': workout.notes, 'precision': 'LEGACY_MINUTES',
        'timestamp_basis': 'LEGACY_RECORDED_AT', 'sport_id': None,
        'inclusion': EVIDENCE[evidence],
    }


def link_legacy(workout, evidence='LEGACY_UNVERIFIED'):
    return LegacyActivityLink.objects.create(
        activity=ActivityRecord.objects.create(**legacy_fields(workout, evidence)),
        workout_log=workout, evidence_code=evidence,
        classified_at=timezone.now() if evidence != 'LEGACY_UNVERIFIED' else None,
    )


def save_explicit_workout(workout):
    if not settings.T3_LEGACY_DUAL_WRITE_ENABLED:
        workout.save(force_insert=True)
        return workout
    with transaction.atomic():
        preference = AthletePreference.objects.select_for_update().filter(user_id=workout.user_id).first()
        if preference is None or preference.write_blocked:
            raise LegacyWriteBlocked
        workout.save(force_insert=True)
        link_legacy(workout, 'V1_EXPLICIT_EXERCISE')
    return workout
