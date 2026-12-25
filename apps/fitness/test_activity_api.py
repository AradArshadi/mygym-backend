from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from io import StringIO
import json
from threading import Barrier
from unittest import skipUnless
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.conf import settings
from django.core.management import call_command
from django.db import connection, connections
from django.test import Client, TestCase, TransactionTestCase, override_settings
from django.urls import resolve
from django.utils import timezone
from jsonschema import Draft202012Validator
import yaml
from datetime import timedelta

from apps.accounts.models import IdempotencyRecord
from apps.api.v2 import utc_timestamp
from apps.catalogue.models import CatalogRevision, CurrentCatalog, Modality, Sport
from apps.catalogue.services import edit_catalog
from apps.training.models import ExercisePrescription, PlanVersion, TrainingDay, TrainingPlan

from .legacy_bridge import link_legacy, save_explicit_workout
from .models import ActivityRecord, ExerciseResult, LegacyActivityLink, ManualActivity, WorkoutExecution, WorkoutLog

ACTIVITIES = '/api/v2/activities/'
WORKOUTS = '/api/v2/workout-executions/'


@lru_cache(maxsize=1)
def response_profile():
    return yaml.safe_load((settings.BASE_DIR / 'openapi/mygym-v2-local.yaml').read_text(encoding='utf-8'))


class ActivityFixtures:
    def setUp(self):
        self.user = get_user_model().objects.create_user(username='activity-athlete')
        self.generation = str(self.user.athlete_preference.data_generation)
        if not CurrentCatalog.objects.exists():
            CurrentCatalog.objects.create(revision=CatalogRevision.objects.create(reason='T3 test'))
        for slug in ('strength', 'running', 'cycling', 'swimming', 'tennis', 'football', 'other'):
            Sport.objects.get_or_create(slug=slug, defaults={'canonical_name': slug.capitalize()})
        with edit_catalog('T3 synthetic exercise') as edit:
            self.exercise = edit.exercise(slug='t3-test-lift', sport=Sport.objects.get(slug='strength'),
                                          modality=Modality.WEIGHTED_REPS, name='Synthetic lift')
            self.revision = str(edit.revision.pk)
        self.client = self.session()

    def session(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)
        client.csrf_token = client.get('/api/v1/auth/csrf/').json()['csrfToken']
        return client

    def send(self, path, body, *, key=None, generation=None, client=None):
        client = client or self.client
        return client.post(path, body, content_type='application/json', HTTP_X_CSRFTOKEN=client.csrf_token,
                           HTTP_X_DATA_GENERATION=generation or self.generation,
                           HTTP_IDEMPOTENCY_KEY=key or str(uuid4()))

    def manual(self, sport='running', metrics=None):
        return {'client_id': str(uuid4()), 'sport': sport, 'duration_seconds': 600,
                'start_at': utc_timestamp(timezone.now() - timedelta(days=1)),
                'metrics': {'distance_m': '2000.000'} if metrics is None else metrics}

    def workout(self):
        end = timezone.now() - timedelta(days=1)
        return {
            'client_id': str(uuid4()), 'sport': 'strength', 'started_at': utc_timestamp(end - timedelta(hours=1)),
            'ended_at': utc_timestamp(end), 'results': [{
                'client_id': str(uuid4()), 'movement_id': str(uuid4()), 'exercise_id': str(self.exercise.pk),
                'exercise_position': 0, 'set_number': 1, 'schema': 'weighted_reps.v1',
                'metrics': {'reps': 5, 'load_kg': '0.000'}, 'catalog_revision': self.revision,
            }],
        }

    def assert_status(self, response, status):
        self.assertEqual(response.status_code, status, response.content)
        payload = response.json()
        request = response.wsgi_request
        method = request.method.lower()
        operation_id = resolve(request.path).func.jcc_operations[method]
        profile = response_profile()
        operation = next(operations[method] for operations in profile['paths'].values()
                         if operations.get(method, {}).get('operationId') == operation_id)
        contract = operation['responses'][str(status)]
        schema = contract['content']['application/json']['schema']
        Draft202012Validator({'components': profile['components'], **schema}).validate(payload)
        for header, definition in contract.get('headers', {}).items():
            if definition.get('required'):
                self.assertIn(header, response.headers)
        return payload


@override_settings(T3_ACTIVITY_ENABLED=True)
class ActivityContractTests(ActivityFixtures, TestCase):
    def test_archived_plan_exact_and_substitute_use_actual_results(self):
        strength = Sport.objects.get(slug='strength')
        with edit_catalog('T3 substitution exercise') as edit:
            substitute = edit.exercise(slug='t3-test-hold', sport=strength, modality=Modality.TIMED_HOLD,
                                       name='Synthetic hold')
            substitution_revision = str(edit.revision.pk)
        plan = TrainingPlan.objects.create(owner=self.user, client_id=uuid4(), sport=strength,
                                           initial_title='Draft title', archived_at=timezone.now())
        version = PlanVersion.objects.create(owner=self.user, plan=plan, client_id=uuid4(),
                                             title='Historical title', version_number=1, catalog_revision_id=self.revision)
        day = TrainingDay.objects.create(version=version, client_id=uuid4(), day_number=1, title='One')
        prescription = ExercisePrescription.objects.create(
            version=version, day=day, client_id=uuid4(), exercise=self.exercise,
            exercise_revision=self.exercise.current_revision, position=0, schema='weighted_reps.v1',
            sets=1, reps=20, load_kg='100.000', rest_s=30,
        )
        PlanVersion.objects.filter(pk=version.pk).update(state='PUBLISHED', published_at=timezone.now())
        payload = dict(self.workout(), plan_version_id=str(version.pk), training_day_id=str(day.pk))
        exact = payload['results'][0]
        exact.update(prescription_id=str(prescription.pk), catalog_revision=None)
        payload['results'].append({
            'client_id': str(uuid4()), 'movement_id': str(uuid4()), 'exercise_id': str(substitute.pk),
            'exercise_position': 4, 'set_number': 2, 'schema': 'timed_hold.v1', 'metrics': {'hold_seconds': 40},
            'replaces_prescription_id': str(prescription.pk), 'catalog_revision': substitution_revision,
        })
        created = self.send(WORKOUTS, payload)
        self.assertEqual(self.assert_status(created, 201)['title'], 'Historical title')
        detail = self.assert_status(self.client.get(created['Location']), 200)
        self.assertEqual([row['metrics'] for row in detail['results']],
                         [{'reps': 5, 'load_kg': '0.000'}, {'hold_seconds': 40}])

    def test_workout_replays_history_and_previous_performance(self):
        payload = dict(self.workout(), notes='Line one\n\tLine two')
        with edit_catalog('Archive T3 synthetic exercise') as edit:
            edit.archive_exercise(self.exercise.pk)
        second = dict(payload['results'][0], client_id=str(uuid4()), movement_id=str(uuid4()), exercise_position=3)
        payload['results'].append(second)
        key = str(uuid4())
        created = self.send(WORKOUTS, payload, key=key)
        ack = self.assert_status(created, 201)
        replay = self.send(WORKOUTS, dict(payload, results=list(reversed(payload['results']))), key=key)
        self.assertEqual(replay.content, created.content)
        self.assertEqual(replay['Idempotency-Replayed'], 'true')
        self.assertEqual(self.assert_status(self.send(WORKOUTS, payload), 200), ack)
        self.assert_status(self.send(WORKOUTS, dict(payload, notes='changed')), 409)
        self.assert_status(self.send(WORKOUTS, dict(payload, notes='changed'), key=key), 409)
        detail = self.assert_status(self.client.get(created['Location']), 200)
        self.assertEqual(detail['results'][0]['metrics']['load_kg'], '0.000')
        exact = self.assert_status(self.client.get(WORKOUTS, {'client_id': payload['client_id']}), 200)
        self.assertEqual(exact['items'][0]['id'], ack['id'])
        exact_activity = self.assert_status(self.client.get(ACTIVITIES, {'execution_client_id': payload['client_id']}), 200)
        self.assertEqual(exact_activity['items'][0]['id'], ack['activity_id'])
        path = f'/api/v2/exercises/{self.exercise.pk}/previous-performance/'
        previous = self.assert_status(self.client.get(path, {'schema': 'weighted_reps.v1'}), 200)
        self.assertEqual(previous['previous']['movement_id'], second['movement_id'])
        self.assertIsNone(self.assert_status(self.client.get(path, {
            'schema': 'weighted_reps.v1', 'before': payload['ended_at'],
        }), 200)['previous'])
        self.assertEqual(WorkoutLog.objects.count(), 1)
        self.client.force_login(get_user_model().objects.create_user(username='t3-foreign'))
        self.assert_status(self.client.get(created['Location']), 404)
        self.assert_status(self.client.get(f"{ACTIVITIES}{ack['activity_id']}/"), 404)

    def test_manual_sports_null_zero_invalid_fields_and_generation(self):
        cases = [
            ('running', {'distance_m': '2000.000'}, {'pace_s_per_km': '300.000', 'average_speed_m_per_s': '3.333'}),
            ('cycling', {'distance_m': '0.000'}, {'distance_m': '0.000', 'average_speed_m_per_s': None}),
            ('swimming', {'mode': 'pool', 'lengths': 8, 'pool_length_m': '25.000'}, {'distance_m': '200.000'}),
            ('swimming', {'mode': 'open_water'}, {'distance_m': None}),
            ('tennis', {'mode': 'match', 'games_won': 0}, {'games_won': 0, 'games_lost': None}),
            ('football', {'mode': 'casual'}, {'goals': None}),
            ('other', {}, {}),
        ]
        for sport, metrics, expected in cases:
            with self.subTest(sport=sport, metrics=metrics):
                payload = self.manual(sport, metrics)
                if sport == 'other':
                    payload['title'] = 'Walking'
                response = self.send(ACTIVITIES, payload)
                activity = self.assert_status(response, 201)
                self.assertEqual(self.assert_status(self.client.get(response['Location']), 200), activity)
                self.assertEqual({key: activity['metrics'][key] for key in expected}, expected)
                self.assert_status(self.send(ACTIVITIES, payload), 200)
        self.assertEqual(LegacyActivityLink.objects.count(), len(cases))
        for payload in [
            self.manual(metrics={'distance_m': '1.0001'}), self.manual(metrics={'goals': None}),
            self.manual('swimming', {'mode': 'pool', 'lengths': 3}),
            dict(self.manual(), start_at='2025-02-31T12:00:00Z'),
        ]:
            self.assert_status(self.send(ACTIVITIES, payload), 400)
        stale = self.assert_status(self.send(ACTIVITIES, self.manual(), generation=str(uuid4())), 409)
        self.assertEqual(stale['error']['code'], 'data_generation_changed')

    @override_settings(T3_LEGACY_DUAL_WRITE_ENABLED=True)
    def test_legacy_classification_notes_and_pagination(self):
        notes = 'x' * 4000 + '🙂'
        manual = save_explicit_workout(WorkoutLog(user=self.user, notes=notes, duration_minutes=7))
        attendance = WorkoutLog.objects.create(user=self.user, source='SESSION')
        link_legacy(attendance, 'VERIFIED_ATTENDANCE')
        unknown = WorkoutLog.objects.create(user=self.user, source='SESSION')
        link_legacy(unknown)
        path = f'{ACTIVITIES}{manual.activity_link.activity_id}/'
        body = self.assert_status(self.client.get(path), 200)
        self.assertEqual((body['inclusion'], body['duration_seconds'], body['notes_length']), ('EXERCISE', 420, 4001))
        self.assertEqual(self.assert_status(self.client.get(path + 'legacy-notes/', {'offset': 4000}), 200)['notes'], '🙂')
        first = self.assert_status(self.client.get(ACTIVITIES, {'limit': 1}), 200)
        second = self.assert_status(self.client.get(ACTIVITIES, {'limit': 1, 'cursor': first['next_cursor']}), 200)
        self.assertEqual([first['items'][0]['inclusion'], second['items'][0]['inclusion']],
                         ['UNCLASSIFIED', 'ATTENDANCE_ONLY'])
        self.assert_status(self.client.get(ACTIVITIES, {'limit': 1, 'cursor': first['next_cursor'], 'sport': 'running'}), 400)


@skipUnless(connection.vendor == 'postgresql', 'Requires independent PostgreSQL connections and row locks')
@override_settings(T3_ACTIVITY_ENABLED=True)
class ActivityConcurrencyTests(ActivityFixtures, TransactionTestCase):
    def run_race(self, path, payload, key=None):
        gate = Barrier(2)

        def worker():
            try:
                client = self.session()
                gate.wait(10)
                return self.send(path, payload, key=key, client=client)
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            jobs = [pool.submit(worker) for _ in range(2)]
            return [job.result(20) for job in jobs]

    def test_concurrent_workout_alternate_keys(self):
        responses = self.run_race(WORKOUTS, self.workout())
        self.assertEqual(sorted(row.status_code for row in responses), [200, 201], [row.content for row in responses])
        self.assertEqual(responses[0].json(), responses[1].json())
        self.assertEqual((WorkoutExecution.objects.count(), ExerciseResult.objects.count(), WorkoutLog.objects.count()), (1, 1, 1))

    def test_concurrent_manual_same_key(self):
        responses = self.run_race(ACTIVITIES, self.manual(), key=str(uuid4()))
        self.assertEqual([row.status_code for row in responses], [201, 201], [row.content for row in responses])
        self.assertEqual(responses[0].content, responses[1].content)
        self.assertEqual((ManualActivity.objects.count(), LegacyActivityLink.objects.count(), IdempotencyRecord.objects.count()), (1, 1, 1))

    def test_failure_after_projection_rolls_back_everything(self):
        from . import activity_services

        real = activity_services.create_activity

        def fail(**fields):
            real(**fields)
            raise RuntimeError('Injected failure after projection')

        payload, key = self.workout(), str(uuid4())
        with patch.object(activity_services, 'create_activity', side_effect=fail):
            with self.assertRaisesRegex(RuntimeError, 'Injected failure'):
                self.send(WORKOUTS, payload, key=key)
        for model in (WorkoutExecution, ExerciseResult, ActivityRecord, LegacyActivityLink, WorkoutLog, IdempotencyRecord):
            self.assertEqual(model.objects.count(), 0)
        self.assert_status(self.send(WORKOUTS, payload, key=key), 201)

    @override_settings(T3_LEGACY_DUAL_WRITE_ENABLED=True)
    def test_reconciliation_resumes_and_preserves_known_provenance(self):
        unknown = WorkoutLog.objects.create(user=self.user, title='Historical session', source='SESSION')
        explicit = save_explicit_workout(WorkoutLog(user=self.user, title='Explicit exercise'))
        self.assert_status(self.send(ACTIVITIES, self.manual()), 201)

        def reconcile(after):
            output = StringIO()
            call_command('reconcile_legacy_activity', writers_paused=True, after_pk=after, batch_size=1, stdout=output)
            return json.loads(output.getvalue())

        first = reconcile(0)
        second = reconcile(first['after_pk'])
        third = reconcile(second['after_pk'])
        replay = reconcile(0)
        self.assertEqual((first['created'], second['created'], third['created'], replay['created']), (1, 0, 0, 0))
        self.assertEqual(first['sha256'], replay['sha256'])
        self.assertEqual(LegacyActivityLink.objects.count(), 3)
        self.assertEqual(unknown.activity_link.activity.inclusion, 'UNCLASSIFIED')
        self.assertEqual(explicit.activity_link.activity.inclusion, 'EXERCISE')
