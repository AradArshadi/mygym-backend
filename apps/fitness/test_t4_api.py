from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from threading import Barrier
from unittest import skipUnless
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.db import connection, connections
from django.test import TestCase, TransactionTestCase, override_settings
from django.utils import timezone as clock

from apps.accounts.idempotency import RECEIPT_LIFETIME
from apps.api.v2 import utc_timestamp
from apps.catalogue.models import Sport
from apps.training.models import ExercisePrescription, PlanVersion, TrainingDay, TrainingPlan

from .legacy_bridge import link_legacy, save_explicit_workout
from .models import ScheduledTraining, WorkoutExecution, WorkoutGoal, WorkoutLog
from .test_activity_api import ACTIVITIES, WORKOUTS, ActivityFixtures

SCHEDULES = '/api/v2/scheduled-trainings/'
PREFERENCES = '/api/v2/account/preferences/'
STATISTICS = f'{ACTIVITIES}statistics/'


class ScheduleFixtures(ActivityFixtures):
    def setUp(self):
        super().setUp()
        self.plan = TrainingPlan.objects.create(owner=self.user, client_id=uuid4(), sport=Sport.objects.get(slug='strength'),
                                                initial_title='Original')
        self.version = PlanVersion.objects.create(owner=self.user, plan=self.plan, client_id=uuid4(),
                                                  title='Published plan', version_number=1, catalog_revision_id=self.revision)
        self.day = TrainingDay.objects.create(version=self.version, client_id=uuid4(), day_number=1, title='Day one')
        self.prescription = ExercisePrescription.objects.create(
            version=self.version, day=self.day, client_id=uuid4(), exercise=self.exercise,
            exercise_revision=self.exercise.current_revision, position=0, schema='weighted_reps.v1',
            sets=1, reps=5, load_kg='20.000', rest_s=30,
        )
        PlanVersion.objects.filter(pk=self.version.pk).update(state='PUBLISHED', published_at=clock.now())
        TrainingPlan.objects.filter(pk=self.plan.pk).update(latest_published_version=self.version)

    def occurrence(self, day):
        return {'client_id': str(uuid4()), 'plan_version_id': str(self.version.pk), 'training_day_id': str(self.day.pk),
                'planned_date': day, 'timezone': 'Europe/Berlin', 'local_time': None, 'planned_for': None}

    def change(self, path, body, tag=None, *, client=None, key=None, generation=None):
        client = client or self.client
        headers = {'HTTP_IF_MATCH': tag} if tag else {}
        return client.patch(path, body, content_type='application/json', HTTP_X_CSRFTOKEN=client.csrf_token,
                            HTTP_X_DATA_GENERATION=generation or self.generation,
                            HTTP_IDEMPOTENCY_KEY=key or str(uuid4()), **headers)

    def completion(self, schedule):
        body = dict(self.workout(), scheduled_training_id=schedule, plan_version_id=str(self.version.pk),
                    training_day_id=str(self.day.pk))
        body['results'][0].update(prescription_id=str(self.prescription.pk), catalog_revision=None)
        return body


@override_settings(T3_ACTIVITY_ENABLED=True, T4_SCHEDULING_ENABLED=True, T2_TRAINING_PLANS_ENABLED=True,
                   T4_PREFERENCES_ENABLED=True)
class ScheduleAcceptance(ScheduleFixtures, TestCase):
    def test_schedule_create_replay_reschedule_complete_and_recover_after_receipt(self):
        current = datetime(2026, 3, 25, 10, tzinfo=timezone.utc)
        with patch.object(clock, 'now', return_value=current):
            body = self.occurrence('2026-03-29')
            key = str(uuid4())
            original = self.send(SCHEDULES, body, key=key)
            created = self.assert_status(original, 201)
            replay = self.send(SCHEDULES, body, key=key)
            self.assertEqual((replay.content, replay['Idempotency-Replayed']), (original.content, 'true'))
            collision = self.assert_status(self.send(SCHEDULES, dict(body, client_id=str(uuid4()))), 409)
            self.assertEqual(collision['error']['code'], 'schedule_exists')
            path = original['Location']
            changed = {'planned_date': '2026-03-30', 'timezone': 'Europe/Berlin', 'local_time': None, 'planned_for': None}
            rescheduled = self.change(path, changed, original['ETag'])
            self.assertEqual(self.assert_status(rescheduled, 200)['planned_date'], '2026-03-30')
            self.assert_status(self.change(path, changed, original['ETag']), 412)
            self.assert_status(self.change(path, changed), 428)
            TrainingPlan.objects.filter(pk=self.plan.pk).update(archived_at=current)
            execution = self.assert_status(self.send(WORKOUTS, self.completion(created['id'])), 201)
            self.assertEqual(execution['scheduled_training_id'], created['id'])
            detail = self.client.get(path)
            completed = self.assert_status(detail, 200)
            self.assertEqual((completed['execution_id'], completed['status'], completed['actual_start_at']),
                             (execution['id'], 'COMPLETED', execution['started_at']))
            self.assertNotEqual(detail['ETag'], rescheduled['ETag'])
            self.assert_status(self.change(path, {'status': 'SKIPPED'}, detail['ETag']), 409)
            self.assert_status(self.send(WORKOUTS, self.completion(created['id'])), 409)
            with patch.object(clock, 'now', return_value=current + RECEIPT_LIFETIME + timedelta(seconds=1)):
                self.assertEqual(self.assert_status(self.send(SCHEDULES, body, key=key), 200), completed)
            exact = self.assert_status(self.client.get(SCHEDULES, {'client_id': body['client_id']}), 200)
            self.assertEqual(exact['items'][0]['status'], 'COMPLETED')

    def test_dst_offsets_order_pagination_original_day_and_isolation(self):
        with patch.object(clock, 'now', return_value=datetime(2026, 3, 25, tzinfo=timezone.utc)):
            spring = self.occurrence('2026-03-29')
            self.assert_status(self.send(SCHEDULES, dict(spring, local_time='02:30',
                                                         planned_for='2026-03-29T02:30:00+01:00')), 400)
            all_day = self.send(SCHEDULES, spring)
            self.assertIsNone(self.assert_status(all_day, 201)['planned_for'])
            fall = dict(self.occurrence('2026-10-25'), local_time='02:30', planned_for='2026-10-25T02:30:00+02:00')
            first = self.send(SCHEDULES, fall)
            self.assertEqual(self.assert_status(first, 201)['planned_for'], '2026-10-25T00:30:00.000Z')
            self.assert_status(self.change(first['Location'], {'status': 'SKIPPED'}, first['ETag']), 200)
            second = self.send(SCHEDULES, dict(fall, client_id=str(uuid4()), planned_for='2026-10-25T02:30:00+01:00'))
            self.assertEqual(self.assert_status(second, 201)['planned_for'], '2026-10-25T01:30:00.000Z')
            query = {'start': '2026-10-24', 'end': '2026-10-26', 'timezone': 'America/New_York', 'limit': 1}
            page = self.assert_status(self.client.get(SCHEDULES, query), 200)
            self.assertEqual((page['items'][0]['view_date'], page['items'][0]['effective_status']), ('2026-10-24', 'SKIPPED'))
            cursor = page['next_cursor']
            next_page = self.assert_status(self.client.get(SCHEDULES, dict(query, cursor=cursor)), 200)
            self.assertEqual(next_page['items'][0]['planned_for'], '2026-10-25T01:30:00.000Z')
            self.assert_status(self.client.get(SCHEDULES, dict(query, cursor=cursor, timezone='UTC')), 400)

        for instant, expected in [('2026-03-29T21:59:00+00:00', 'PLANNED'), ('2026-03-29T22:00:00+00:00', 'MISSED')]:
            with patch.object(clock, 'now', return_value=datetime.fromisoformat(instant)):
                exact = self.assert_status(self.client.get(SCHEDULES, {'client_id': spring['client_id']}), 200)
                self.assertEqual(exact['items'][0]['effective_status'], expected)
                self.assertEqual(self.client.get(all_day['Location'])['ETag'], all_day['ETag'])
        self.client.force_login(get_user_model().objects.create_user(username='other-schedule-owner'))
        self.assert_status(self.client.get(all_day['Location']), 404)
        self.assertEqual(self.assert_status(self.client.get(SCHEDULES, {'client_id': spring['client_id']}), 200)['items'], [])

    def test_preferences_patch_has_conditional_replay_and_generation_guard(self):
        previous = self.client.get(PREFERENCES)
        key = str(uuid4())
        body = {'reporting_timezone': 'America/New_York'}
        updated = self.change(PREFERENCES, body, previous['ETag'], key=key)
        current = self.assert_status(updated, 200)
        self.assertEqual((current['reporting_timezone'], current['data_generation']),
                         ('America/New_York', self.generation))
        self.assertNotEqual(previous['ETag'], updated['ETag'])
        replay = self.change(PREFERENCES, body, previous['ETag'], key=key)
        self.assertEqual((replay.content, replay['Idempotency-Replayed']), (updated.content, 'true'))
        self.assert_status(self.change(PREFERENCES, body, previous['ETag']), 412)
        stale = self.assert_status(self.change(PREFERENCES, body, previous['ETag'], key=key, generation=str(uuid4())), 409)
        self.assertEqual(stale['error']['code'], 'data_generation_changed')


@override_settings(T3_ACTIVITY_ENABLED=True, T3_LEGACY_DUAL_WRITE_ENABLED=True, T4_STATISTICS_ENABLED=True)
class StatisticsAcceptance(ActivityFixtures, TransactionTestCase):
    def statistics(self, start, end, **filters):
        return self.assert_status(self.client.get(STATISTICS, {
            'start': start, 'end': end, 'timezone': 'Europe/Berlin', **filters,
        }), 200)

    def test_spring_dst_filter_legacy_and_v1_goal(self):
        as_of = datetime(2026, 3, 29, 22, 30, tzinfo=timezone.utc)
        with patch.object(clock, 'now', return_value=as_of):
            for stamp, duration in [('2026-03-28T23:00:00Z', 600), ('2026-03-29T21:59:00Z', 601)]:
                self.assert_status(self.send(ACTIVITIES, dict(self.manual(), start_at=stamp, duration_seconds=duration)), 201)
            self.assert_status(self.send(ACTIVITIES, dict(self.manual(), start_at='2026-03-29T22:31:00Z',
                                                         duration_seconds=60)), 201)
            save_explicit_workout(WorkoutLog(user=self.user, duration_minutes=7,
                                            logged_at=datetime(2026, 3, 29, 21, tzinfo=timezone.utc)))
            for source, evidence in [('SESSION', 'VERIFIED_ATTENDANCE'), ('IMPORTED', 'LEGACY_UNVERIFIED')]:
                link_legacy(WorkoutLog.objects.create(user=self.user, source=source, logged_at=as_of - timedelta(hours=2)),
                            evidence)
            other = get_user_model().objects.create_user(username='other-statistics-owner')
            save_explicit_workout(WorkoutLog(user=other, duration_minutes=99, logged_at=as_of - timedelta(hours=2)))
            self.assertEqual(self.client.patch('/api/v1/customer/goal/', {'weekly_target': 1}, content_type='application/json',
                                               HTTP_X_CSRFTOKEN=self.client.csrf_token).status_code, 200)
            result = self.statistics('2026-03-29', '2026-03-31')
            self.assertEqual((result['weekly_count'], result['weekly_target'], result['weekly_streak']), (0, 1, 1))
            self.assertEqual(result['buckets'], [
                {'date': '2026-03-29', 'count': 3, 'duration_seconds': 1621},
                {'date': '2026-03-30', 'count': 0, 'duration_seconds': 0},
            ])
            self.assertEqual(result['legacy_counts'], {'EXERCISE': {'MANUAL': 1}, 'ATTENDANCE_ONLY': {'SESSION': 1},
                                                       'UNCLASSIFIED': {'IMPORTED': 1}})
            filtered = self.statistics('2026-03-29', '2026-03-31', sport='running')
            self.assertEqual((filtered['range_count'], filtered['range_duration_seconds'], filtered['weekly_streak']), (2, 1201, 1))
            self.assertEqual(sum(sum(group.values()) for group in filtered['legacy_counts'].values()), 0)
            WorkoutGoal.objects.filter(user=self.user).update(weekly_target=0)
            self.assert_status(self.client.get(STATISTICS, {'start': '2026-03-29', 'end': '2026-03-31',
                                                            'timezone': 'Europe/Berlin'}), 503)

    def test_reporting_date_when_fall_back_crosses_midnight(self):
        as_of = datetime(2009, 11, 1, 5, tzinfo=timezone.utc)
        with patch.object(clock, 'now', return_value=as_of):
            for stamp in ('2009-11-01T03:00:00Z', '2009-11-01T03:30:00Z', '2009-11-01T04:00:00Z'):
                self.assert_status(self.send(ACTIVITIES, dict(self.manual(), start_at=stamp, duration_seconds=60)), 201)
            result = self.statistics('2009-10-31', '2009-11-02', timezone='America/Goose_Bay')
        self.assertEqual([row['count'] for row in result['buckets']], [1, 2])

    def test_autumn_fold_and_iso_streak_limit(self):
        as_of = datetime(2026, 10, 25, 12, tzinfo=timezone.utc)
        with patch.object(clock, 'now', return_value=as_of):
            WorkoutGoal.objects.create(user=self.user, weekly_target=1)
            for week in range(1, 53):
                save_explicit_workout(WorkoutLog(user=self.user, duration_minutes=1, logged_at=as_of - timedelta(weeks=week)))
            self.assertEqual(self.statistics('2026-10-25', '2026-10-26')['weekly_streak'], 51)
            for stamp in ('2026-10-24T22:00:00Z', '2026-10-25T00:30:00Z', '2026-10-25T01:30:00Z'):
                self.assert_status(self.send(ACTIVITIES, dict(self.manual(), start_at=stamp)), 201)
            result = self.statistics('2026-10-25', '2026-10-26')
            self.assertEqual((result['range_count'], result['weekly_count'], result['weekly_goal_percent'],
                              result['weekly_streak']), (3, 3, 100, 52))


@skipUnless(connection.vendor == 'postgresql', 'Requires independent PostgreSQL transactions')
@override_settings(T3_ACTIVITY_ENABLED=True, T4_SCHEDULING_ENABLED=True)
class ScheduleConcurrency(ScheduleFixtures, TransactionTestCase):
    def test_skip_and_complete_have_one_winner(self):
        day = (clock.now().date() + timedelta(days=2)).isoformat()
        created = self.send(SCHEDULES, self.occurrence(day))
        row = self.assert_status(created, 201)
        completion = self.completion(row['id'])
        gate = Barrier(2)

        def run(action):
            try:
                client = self.session()
                gate.wait(10)
                return action(client)
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            jobs = [
                pool.submit(run, lambda client: self.change(created['Location'], {'status': 'SKIPPED'},
                                                             created['ETag'], client=client)),
                pool.submit(run, lambda client: self.send(WORKOUTS, completion, client=client)),
            ]
            skip, finish = (job.result(20) for job in jobs)
        self.assertIn((skip.status_code, finish.status_code), ((200, 409), (412, 201)))
        occurrence = ScheduledTraining.objects.get(pk=row['id'])
        self.assertEqual(WorkoutExecution.objects.count(), int(occurrence.status == 'COMPLETED'))
        self.assertEqual(occurrence.effective_execution_id is not None, occurrence.status == 'COMPLETED')
