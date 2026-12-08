import hashlib
import json

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction

from apps.accounts.models import AthletePreference
from apps.fitness.models import ActivityRecord, LegacyActivityLink, WorkoutLog


class Command(BaseCommand):
    help = 'Rehearse exact legacy activity linkage on an isolated PostgreSQL snapshot with writers paused.'

    def add_arguments(self, parser):
        parser.add_argument('--writers-paused', action='store_true', required=True)
        parser.add_argument('--after-pk', type=int, default=0)
        parser.add_argument('--batch-size', type=int, default=250)

    def handle(self, *args, **options):
        database = connection.settings_dict
        if (
            settings.IS_PRODUCTION or settings.ENVIRONMENT != 'test' or connection.vendor != 'postgresql'
            or database['HOST'] not in {'localhost', '127.0.0.1'}
            or not database['NAME'].startswith(('t3_', 'test_t3_'))
        ):
            raise CommandError('Use a disposable loopback PostgreSQL database named t3_* with ENVIRONMENT=test.')
        after = options['after_pk']
        size = options['batch_size']
        if after < 0 or not 1 <= size <= 1000:
            raise CommandError('Use a nonnegative checkpoint and batch size 1–1000.')

        candidates = list(WorkoutLog.objects.filter(pk__gt=after).order_by('pk').values_list('pk', 'user_id')[:size])
        checksum = hashlib.sha256()
        created = 0
        for pk, owner_id in candidates:
            with transaction.atomic():
                preference = AthletePreference.objects.select_for_update().filter(user_id=owner_id).first()
                if preference is None or preference.write_blocked:
                    raise CommandError(f'Legacy row {pk} has no writable account generation.')
                workout = WorkoutLog.objects.select_for_update().filter(pk=pk, user_id=owner_id).first()
                if workout is None:
                    raise CommandError(f'Legacy row {pk} disappeared or changed owner during rehearsal.')
                expected = {
                    'owner_id': owner_id, 'source': 'LEGACY', 'start_at': workout.logged_at,
                    'duration_seconds': workout.duration_minutes * 60, 'title': workout.title,
                    'notes': workout.notes, 'precision': 'LEGACY_MINUTES',
                    'timestamp_basis': 'LEGACY_RECORDED_AT', 'sport_id': None,
                    'inclusion': 'UNCLASSIFIED',
                }
                link = LegacyActivityLink.objects.select_related('activity').filter(workout_log=workout).first()
                if link is None:
                    activity = ActivityRecord.objects.create(**expected)
                    LegacyActivityLink.objects.create(activity=activity, workout_log=workout, evidence_code='LEGACY_UNVERIFIED')
                    created += 1
                elif link.activity.source != 'LEGACY':
                    self._verify_projection(link.activity, workout)
                elif any(getattr(link.activity, key) != value for key, value in expected.items()):
                    raise CommandError(f'Canonical data differs for legacy row {pk}. Review its provenance before retry.')
                checksum.update(json.dumps([
                    str(pk), str(owner_id), workout.logged_at.isoformat(), workout.duration_minutes,
                    workout.title, workout.workout_type, workout.source, workout.notes, workout.created_at.isoformat(),
                ], separators=(',', ':'), ensure_ascii=False).encode())
                checksum.update(b'\n')
            after = pk
        self.stdout.write(json.dumps({
            'processed': len(candidates), 'created': created, 'after_pk': after, 'sha256': checksum.hexdigest(),
        }, sort_keys=True))

    @staticmethod
    def _verify_projection(activity, workout):
        if (
            activity.owner_id != workout.user_id or activity.start_at != workout.logged_at
            or activity.duration_seconds // 60 != workout.duration_minutes
            or activity.title[:120] != workout.title or activity.notes != workout.notes
            or workout.source != WorkoutLog.Source.MANUAL
            or activity.sport_id is None or workout.workout_type != activity.sport.canonical_name[:80]
        ):
            raise CommandError(f'Legacy projection differs for row {workout.pk}.')
