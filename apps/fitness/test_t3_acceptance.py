from datetime import datetime, timezone
from io import StringIO
import json
from unittest import skipUnless

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.db.models import RestrictedError
from django.test import TestCase, TransactionTestCase, override_settings
from django.urls import reverse

from apps.analytics.demo_seed import (
    DEMO_USERNAME_PREFIX, DEMO_WORKOUT_NOTE, DEMO_WORKOUT_SOURCE,
    RealisticDemoSeeder, reset_realistic_demo_data,
)

from .models import ActivityRecord, LegacyActivityLink, WorkoutLog
from .test_activity_api import ACTIVITIES, WORKOUTS, ActivityFixtures


@override_settings(T3_ACTIVITY_ENABLED=True, T3_LEGACY_DUAL_WRITE_ENABLED=True)
class LegacyWriterAcceptance(ActivityFixtures, TestCase):
    def test_rest_html_and_v2_writers_preserve_exact_links(self):
        for path in ('/api/fitness/workouts/', '/api/v1/fitness/workouts/'):
            response = self.client.post(path, {'title': path, 'duration_minutes': 17},
                                        content_type='application/json', HTTP_X_CSRFTOKEN=self.client.csrf_token)
            self.assertEqual(response.status_code, 201, response.content)
        response = self.client.post(reverse('log_workout'), {'title': 'HTML', 'duration_minutes': 23},
                                    HTTP_X_CSRFTOKEN=self.client.csrf_token)
        self.assertRedirects(response, reverse('fitness_home'), fetch_redirect_response=False)
        self.assert_status(self.send(WORKOUTS, self.workout()), 201)
        self.assert_status(self.send(ACTIVITIES, dict(self.manual(), duration_seconds=601)), 201)

        links = list(LegacyActivityLink.objects.select_related('workout_log', 'activity').order_by('workout_log_id'))
        self.assertEqual((WorkoutLog.objects.count(), ActivityRecord.objects.count(), len(links)), (5, 5, 5))
        self.assertEqual([link.activity.source for link in links[:3]], ['LEGACY'] * 3)
        self.assertEqual([link.evidence_code for link in links[:3]], ['V1_EXPLICIT_EXERCISE'] * 3)
        self.assertEqual([link.activity.source for link in links[3:]], ['EXECUTION', 'MANUAL'])
        for link in links:
            self.assertEqual(link.activity.owner_id, link.workout_log.user_id)
            self.assertEqual(link.activity.start_at, link.workout_log.logged_at)
            self.assertEqual(link.activity.duration_seconds // 60, link.workout_log.duration_minutes)
        with self.assertRaises(RestrictedError):
            links[0].workout_log.delete()
        self.user.delete()
        self.assertFalse(WorkoutLog.objects.exists())
        self.assertFalse(ActivityRecord.objects.exists())
        self.assertFalse(LegacyActivityLink.objects.exists())

    def test_admin_writes_blocked_and_demo_cleanup_matches_provenance(self):
        demo = get_user_model().objects.create_user(username=DEMO_USERNAME_PREFIX + 'acceptance')
        seed = RealisticDemoSeeder(workouts_per_customer=2)
        self.assertEqual(seed._create_workouts([demo]), 2)
        ordinary = WorkoutLog.objects.create(user=demo, source='MANUAL', notes=DEMO_WORKOUT_NOTE)
        self.assertEqual(reset_realistic_demo_data(), 2)
        self.assertEqual(list(WorkoutLog.objects.values_list('pk', flat=True)), [ordinary.pk])
        staff = get_user_model().objects.create_superuser(username='acceptance-admin')
        client = self.client_class()
        client.force_login(staff)
        for url in ('/admin/fitness/workoutlog/add/', f'/admin/fitness/workoutlog/{ordinary.pk}/change/',
                    f'/admin/fitness/workoutlog/{ordinary.pk}/delete/'):
            self.assertEqual(client.post(url).status_code, 403)
        client.post('/admin/fitness/workoutlog/', {'action': 'delete_selected', '_selected_action': [ordinary.pk]})
        self.assertTrue(WorkoutLog.objects.filter(pk=ordinary.pk).exists())


@skipUnless(connection.vendor == 'postgresql', 'Requires disposable PostgreSQL')
@override_settings(T3_ACTIVITY_ENABLED=True, T3_LEGACY_DUAL_WRITE_ENABLED=True)
class HistoricalReconciliationAcceptance(TransactionTestCase):
    def test_pre_t3_snapshot_migrates_and_reconciles_twice(self):
        executor = MigrationExecutor(connection)
        latest = executor.loader.graph.leaf_nodes()
        baseline = next(key for key in executor.loader.graph.nodes if key[0] == 'fitness' and key[1].startswith('0002_'))
        self.addCleanup(lambda: MigrationExecutor(connection).migrate(latest))
        executor.migrate([baseline])
        historical = executor.loader.project_state([baseline, ('accounts', '0004_idempotencyrecord')]).apps
        user_model = historical.get_model('accounts', 'User')
        preference = historical.get_model('accounts', 'AthletePreference')
        old_logs = historical.get_model('fitness', 'WorkoutLog')
        first, second, demo = [
            user_model.objects.create(username=name)
            for name in ('historical-one', 'historical-two', DEMO_USERNAME_PREFIX + 'snapshot')
        ]
        for user in (first, second, demo):
            preference.objects.create(user_id=user.pk)
        when = datetime(2025, 10, 26, 1, 30, tzinfo=timezone.utc)
        for user, source, minutes, notes in [
            (first, 'MANUAL', 45, 'Historical workout'),
            (first, 'SESSION', 30, 'Historical session'),
            (first, 'SESSION', 15, 'Verified attendance'),
            (second, 'IMPORTED', 20, 'Imported history'),
            (second, 'MANUAL', 0, 'Long notes\n' + 'x' * 4300),
            (demo, DEMO_WORKOUT_SOURCE, 35, DEMO_WORKOUT_NOTE),
        ]:
            old_logs.objects.create(user_id=user.pk, source=source, duration_minutes=minutes,
                                    logged_at=when, title='Historical activity', notes=notes)
        original = list(old_logs.objects.order_by('pk').values())
        MigrationExecutor(connection).migrate(latest)
        self.assertEqual(list(WorkoutLog.objects.order_by('pk').values()), original)

        from .legacy_bridge import link_legacy, save_explicit_workout

        link_legacy(WorkoutLog.objects.get(notes='Historical workout'), 'V1_EXPLICIT_EXERCISE')
        link_legacy(WorkoutLog.objects.get(notes='Verified attendance'), 'VERIFIED_ATTENDANCE')
        save_explicit_workout(WorkoutLog(user_id=second.pk, title='Live bridge', duration_minutes=12, logged_at=when))
        source_rows = list(WorkoutLog.objects.order_by('pk').values())

        def replay():
            batches = []
            cursor = 0
            while True:
                output = StringIO()
                call_command('reconcile_legacy_activity', writers_paused=True, after_pk=cursor,
                             batch_size=2, stdout=output)
                result = json.loads(output.getvalue())
                if not result['processed']:
                    return batches
                batches.append(result)
                cursor = result['after_pk']

        initial = replay()
        self.assertEqual(sum(row['created'] for row in initial), 3)
        canonical = list(ActivityRecord.objects.order_by('pk').values())
        repeated = replay()
        self.assertEqual(repeated, [dict(row, created=0) for row in initial])
        self.assertEqual(list(WorkoutLog.objects.order_by('pk').values()), source_rows)
        self.assertEqual(list(ActivityRecord.objects.order_by('pk').values()), canonical)
        self.assertEqual(LegacyActivityLink.objects.count(), 6)

        for user, legacy, eligible, attendance, unknown in (
            (first, (3, 90), (1, 45), (1, 15), (1, 30)),
            (second, (3, 32), (1, 12), (0, 0), (2, 20)),
        ):
            logs = list(WorkoutLog.objects.filter(user_id=user.pk))
            rows = list(ActivityRecord.objects.filter(owner_id=user.pk))
            self.assertEqual((len(logs), sum(row.duration_minutes for row in logs)), legacy)
            self.assertEqual((len(rows), sum(row.duration_seconds for row in rows) // 60), legacy)
            for classification, expected in zip(('EXERCISE', 'ATTENDANCE_ONLY', 'UNCLASSIFIED'),
                                                  (eligible, attendance, unknown)):
                matching = [row for row in rows if row.inclusion == classification]
                self.assertEqual((len(matching), sum(row.duration_seconds for row in matching) // 60), expected)
        self.assertFalse(ActivityRecord.objects.filter(owner_id=demo.pk).exists())
