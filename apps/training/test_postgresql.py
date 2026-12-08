from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest import skipUnless
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.db import IntegrityError, connection, connections, transaction
from django.test import Client, TransactionTestCase, override_settings

from apps.accounts.models import AthletePreference, IdempotencyRecord
from apps.catalogue.models import CatalogRevision, CurrentCatalog, Modality, Sport
from apps.catalogue.services import edit_catalog

from .models import ExercisePrescription, PlanVersion, TrainingDay, TrainingPlan


@skipUnless(connection.vendor == 'postgresql', 'Requires independent PostgreSQL connections and row locks')
@override_settings(T1_CATALOGUE_ENABLED=True, T2_TRAINING_PLANS_ENABLED=True)
class TrainingConcurrencyTests(TransactionTestCase):
    def setUp(self):
        if not CurrentCatalog.objects.exists():
            CurrentCatalog.objects.create(revision=CatalogRevision.objects.create(reason='Concurrency fixture'))
        strength, _ = Sport.objects.get_or_create(slug='strength', defaults={'canonical_name': 'Strength'})
        self.user = get_user_model().objects.create_user(username='training-racer')
        self.generation = str(self.user.athlete_preference.data_generation)
        with edit_catalog('Synthetic exercise for race tests') as editor:
            self.exercise = editor.exercise(slug='race-fixture', sport=strength,
                                           modality=Modality.TIMED_HOLD, name='Synthetic hold')
            self.revision = str(editor.revision.pk)

    def send(self, method, path, body, *, tag=None, key=None, gate=None):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)
        csrf = client.get('/api/v1/auth/csrf/').json()['csrfToken']
        headers = {'HTTP_IDEMPOTENCY_KEY': key or str(uuid4()), 'HTTP_X_DATA_GENERATION': self.generation,
                   'HTTP_X_CSRFTOKEN': csrf}
        if tag:
            headers['HTTP_IF_MATCH'] = tag
        if gate:
            gate.wait(timeout=10)
        return getattr(client, method)(path, body, content_type='application/json', **headers)

    def run_pair(self, one, two):
        gate = Barrier(2)

        def run(method, path, body, kwargs):
            try:
                return self.send(method, path, body, gate=gate, **kwargs)
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            left = pool.submit(run, *one)
            right = pool.submit(run, *two)
            return left.result(15), right.result(15)

    def plan(self):
        return self.send('post', '/api/v2/training-plans/',
                         {'client_id': str(uuid4()), 'sport': 'strength', 'title': 'Concurrency plan'})

    def draft(self, plan):
        return self.send('post', plan['Location'] + 'versions/',
                         {'client_id': str(uuid4()), 'previous_version_id': None}, tag=plan['ETag'])

    def ready_draft(self):
        draft = self.draft(self.plan())
        self.assertEqual(draft.status_code, 201, draft.content)
        response = self.send('put', draft['Location'], {
            'title': 'Ready', 'catalog_revision': self.revision,
            'days': [{'client_id': str(uuid4()), 'day_number': 1, 'title': 'One',
                      'prescriptions': [{'client_id': str(uuid4()), 'exercise_id': str(self.exercise.pk),
                                         'position': 0, 'schema': 'timed_hold.v1',
                                         'prescription': {'sets': 1, 'hold_seconds': 30, 'rest_s': 0}}]}],
        }, tag=draft['ETag'])
        self.assertEqual(response.status_code, 200, response.content)
        return draft['Location'], response['ETag'], response.json()

    def test_same_key_replays_and_alternate_keys_recover_same_identity(self):
        path = '/api/v2/training-plans/'
        payload = {'client_id': str(uuid4()), 'sport': 'strength', 'title': 'One plan'}
        key = str(uuid4())
        command = ('post', path, payload, {'key': key})
        one, two = self.run_pair(command, command)
        self.assertEqual((one.status_code, two.status_code, one.content), (201, 201, two.content))
        self.assertEqual(sorted([one.headers.get('Idempotency-Replayed', ''), two.headers.get('Idempotency-Replayed', '')]), ['', 'true'])
        self.assertEqual(TrainingPlan.objects.count(), 1)
        self.assertEqual(IdempotencyRecord.objects.count(), 1)
        new_payload = dict(payload, client_id=str(uuid4()))
        results = self.run_pair(('post', path, new_payload, {}), ('post', path, new_payload, {}))
        self.assertEqual(sorted(result.status_code for result in results), [200, 201])
        self.assertEqual(results[0].json()['id'], results[1].json()['id'])

    def test_simultaneous_draft_creations_leave_one_recoverable_draft(self):
        plan = self.plan()
        path = plan['Location'] + 'versions/'
        results = self.run_pair(*[
            ('post', path, {'client_id': str(uuid4()), 'previous_version_id': None}, {'tag': plan['ETag']})
            for _ in range(2)
        ])
        self.assertEqual(sorted(result.status_code for result in results), [201, 412])
        self.assertEqual(PlanVersion.objects.filter(state='DRAFT').count(), 1)
        self.assertEqual(TrainingPlan.objects.get().current_draft_version_id, PlanVersion.objects.get().pk)

    def test_publish_and_abandon_race_leaves_one_final_state(self):
        path, tag, body = self.ready_draft()
        results = self.run_pair(('post', path + 'publish/', {}, {'tag': tag}),
                                ('post', path + 'abandon/', {}, {'tag': tag}))
        self.assertEqual(sorted(result.status_code for result in results), [200, 412])
        winner = next(result.json() for result in results if result.status_code == 200)
        saved = PlanVersion.objects.get()
        self.assertEqual(saved.state, winner['state'])
        self.assertEqual(winner['day_id_map'], body['day_id_map'])
        self.assertIsNone(TrainingPlan.objects.get().current_draft_version_id)
        with self.assertRaises(IntegrityError), transaction.atomic():
            PlanVersion.objects.filter(pk=saved.pk).update(title='Direct rewrite')
        with self.assertRaises(IntegrityError), transaction.atomic():
            TrainingDay.objects.filter(version=saved).update(title='Direct rewrite')
        with self.assertRaises(IntegrityError), transaction.atomic():
            ExercisePrescription.objects.filter(version=saved).update(sets=2)

    def test_lock_timeout_has_no_acknowledgement_and_same_key_can_retry(self):
        body = {'client_id': str(uuid4()), 'sport': 'strength', 'title': 'Wait for actor lock'}
        key = str(uuid4())

        def wait_for_lock():
            try:
                return self.send('post', '/api/v2/training-plans/', body, key=key)
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=1) as pool:
            with transaction.atomic():
                AthletePreference.objects.select_for_update().get(user_id=self.user.pk)
                response = pool.submit(wait_for_lock).result(12)
                self.assertEqual(response.status_code, 503)
                self.assertEqual(response['Retry-After'], '2')
                self.assertEqual(response.json()['error']['code'], 'command_in_progress')
                self.assertFalse(IdempotencyRecord.objects.filter(key=key).exists())
        self.assertEqual(self.send('post', '/api/v2/training-plans/', body, key=key).status_code, 201)
