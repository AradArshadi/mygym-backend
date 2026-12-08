from uuid import uuid4

from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings

from apps.catalogue.models import Modality, Sport
from apps.catalogue.services import edit_catalog


@override_settings(T1_CATALOGUE_ENABLED=True, T2_TRAINING_PLANS_ENABLED=True)
class TrainingContractTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_user(username='training-owner')
        cls.other = get_user_model().objects.create_user(username='other-training-owner')
        with edit_catalog('Synthetic plan fixture') as edit:
            cls.exercise = edit.exercise(slug='training-fixture', sport=Sport.objects.get(slug='strength'),
                                         modality=Modality.WEIGHTED_REPS, name='Synthetic exercise')
            cls.catalog_revision = str(edit.revision.pk)

    def setUp(self):
        self.client = Client(enforce_csrf_checks=True)
        self.client.force_login(self.user)
        self.csrf = self.client.get('/api/v1/auth/csrf/').json()['csrfToken']
        self.generation = str(self.user.athlete_preference.data_generation)

    def write(self, method, path, body, *, tag=None, key=None, generation=None):
        headers = {
            'HTTP_X_CSRFTOKEN': self.csrf, 'HTTP_X_DATA_GENERATION': generation or self.generation,
            'HTTP_IDEMPOTENCY_KEY': key or str(uuid4()),
        }
        if tag is not None:
            headers['HTTP_IF_MATCH'] = tag
        return getattr(self.client, method)(path, body, content_type='application/json', **headers)

    def create_plan(self, **kwargs):
        return self.write('post', '/api/v2/training-plans/',
                          {'client_id': str(uuid4()), 'sport': 'strength', 'title': 'First plan'}, **kwargs)

    def create_version(self, plan, *, client_id=None, previous=None, **kwargs):
        return self.write('post', plan['Location'] + 'versions/',
                          {'client_id': client_id or str(uuid4()), 'previous_version_id': previous},
                          tag=kwargs.pop('tag', plan['ETag']), **kwargs)

    def draft_payload(self):
        return {
            'title': 'Reviewed draft', 'catalog_revision': self.catalog_revision, 'days': [{
                'client_id': str(uuid4()), 'day_number': 1, 'title': 'Day one',
                'preferred_weekdays': [5, 1],
                'prescriptions': [{
                    'client_id': str(uuid4()), 'exercise_id': str(self.exercise.pk), 'position': 0,
                    'schema': 'weighted_reps.v1', 'prescription': {'sets': 3, 'reps': 8, 'rest_s': 90, 'load_kg': '25.000'},
                }],
            }],
        }

    def test_owner_lifecycle_replays_and_exact_reconciliation(self):
        preferences = self.client.get('/api/v2/account/preferences/')
        self.assertEqual(preferences.status_code, 200, preferences.content)
        self.assertEqual(preferences.json()['data_generation'], self.generation)
        plan = self.create_plan()
        self.assertEqual(plan.status_code, 201, plan.content)
        draft = self.create_version(plan)
        self.assertEqual(draft.status_code, 201, draft.content)
        version_path = draft['Location']
        payload = self.draft_payload()
        edited = self.write('put', version_path, payload, tag=draft['ETag'])
        self.assertEqual(edited.status_code, 200, edited.content)
        self.assertEqual(edited['X-Parent-ETag'], draft['X-Parent-ETag'])
        self.assertEqual(edited.json()['days'][0]['preferred_weekdays'], [1, 5])
        key = str(uuid4())
        published = self.write('post', version_path + 'publish/', {}, tag=edited['ETag'], key=key)
        self.assertEqual(published.status_code, 200, published.content)
        self.assertEqual(published.json()['day_id_map'], edited.json()['day_id_map'])
        replay = self.write('post', version_path + 'publish/', {}, tag=edited['ETag'], key=key)
        self.assertEqual((replay.content, replay['ETag'], replay['Idempotency-Replayed']),
                         (published.content, published['ETag'], 'true'))
        self.assertNotEqual(replay['X-Request-ID'], published['X-Request-ID'])
        found = self.client.get(plan['Location'] + 'versions/', {'client_id': draft.json()['client_id']})
        self.assertEqual(found.json()['items'][0]['state'], 'PUBLISHED')
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(version_path).status_code, 404)
        self.assertEqual(self.client.get(plan['Location'] + 'versions/').status_code, 404)

    def test_second_draft_is_rejected_with_owned_recovery_metadata(self):
        plan = self.create_plan()
        self.assertEqual(plan.status_code, 201, plan.content)
        draft = self.create_version(plan)
        conflict = self.create_version(plan, tag=draft['X-Parent-ETag'])
        self.assertEqual(conflict.status_code, 409)
        self.assertEqual(conflict.json()['error']['meta']['draft_version_id'], draft.json()['id'])

    def test_strict_http_and_stale_generation(self):
        plan = self.create_plan()
        path = plan['Location']
        self.assertEqual(self.write('patch', path, {'archived': True}).status_code, 428)
        self.assertEqual(self.write('patch', path, {'archived': True}, tag='W/"weak"').status_code, 400)
        self.assertEqual(self.write('patch', path, {'archived': True}, tag='"stale"').status_code, 412)
        self.assertEqual(self.write('patch', path, {'archived': 'true'}, tag=plan['ETag']).status_code, 400)
        self.assertEqual(self.write('patch', path, '{"archived":false,"archived":true}', tag=plan['ETag']).status_code, 400)
        self.assertEqual(self.client.patch(path, {}, content_type='application/json').status_code, 403)
        self.assertEqual(self.write('patch', path, {'archived': True}, tag=plan['ETag'],
                                    generation=str(uuid4())).json()['error']['code'], 'data_generation_changed')
        self.client.logout()
        self.assertEqual(self.client.patch(path, {}, content_type='application/json').status_code, 401)

    def test_retained_identity_survives_expiry_and_generation_rotation(self):
        from datetime import timedelta

        from django.utils import timezone

        from apps.accounts.generation import rotate_generation
        from apps.accounts.models import IdempotencyRecord

        payload = {'client_id': str(uuid4()), 'sport': 'strength', 'title': 'First plan'}
        path = '/api/v2/training-plans/'
        key = str(uuid4())
        created = self.write('post', path, payload, key=key)
        replay = self.write('post', path, dict(payload, title=' First plan '), key=key)
        self.assertEqual((replay.status_code, replay.content), (201, created.content))
        changed = dict(payload, title='Different plan')
        self.assertEqual(self.write('post', path, changed, key=key).json()['error']['code'], 'idempotency_conflict')
        now = timezone.now()
        IdempotencyRecord.objects.filter(key=key).update(committed_at=now - timedelta(days=31), expires_at=now - timedelta(days=1))
        recovered = self.write('post', path, payload, key=key)
        self.assertEqual((recovered.status_code, recovered.json()['id']), (200, created.json()['id']))
        self.assertEqual(self.write('post', path, changed).json()['error']['code'], 'client_id_conflict')
        with rotate_generation(self.user.pk) as preference:
            new = str(preference.data_generation)
        self.assertFalse(IdempotencyRecord.objects.filter(actor=self.user).exists())
        self.assertEqual(self.write('post', path, payload, key=key).json()['error']['code'], 'data_generation_changed')
        self.assertEqual(self.write('post', path, payload, generation=new).status_code, 200)

    def test_abandon_archive_unarchive_and_retained_version_recovery(self):
        plan = self.create_plan()
        client_id = str(uuid4())
        draft = self.create_version(plan, client_id=client_id)
        archived = {'archived': True}
        blocked = self.write('patch', plan['Location'], archived, tag=draft['X-Parent-ETag'])
        self.assertEqual(blocked.json()['error']['code'], 'draft_exists')
        abandoned = self.write('post', draft['Location'] + 'abandon/', {}, tag=draft['ETag'])
        self.assertEqual(abandoned.json()['state'], 'ABANDONED')
        recovered = self.create_version(plan, client_id=client_id)
        self.assertEqual((recovered.status_code, recovered.json()['id']), (200, draft.json()['id']))
        archived = self.write('patch', plan['Location'], archived, tag=abandoned['X-Parent-ETag'])
        self.assertIsNotNone(archived.json()['archived_at'])
        self.assertEqual(self.client.get('/api/v2/training-plans/').json()['items'], [])
        exact = self.client.get('/api/v2/training-plans/', {'client_id': plan.json()['client_id']})
        self.assertEqual(exact.json()['items'][0]['id'], plan.json()['id'])
        self.assertEqual(self.create_version(plan, tag=archived['ETag']).json()['error']['code'], 'invalid_state')
        unarchived = self.write('patch', plan['Location'], {'archived': False}, tag=archived['ETag'])
        self.assertIsNone(unarchived.json()['archived_at'])
        replacement = self.create_version(plan, tag=unarchived['ETag'])
        self.assertEqual(replacement.json()['version'], 2)

    def test_copy_allocates_new_ids_and_edit_keeps_logical_mappings(self):
        plan = self.create_plan()
        draft = self.create_version(plan)
        payload = self.draft_payload()
        edited = self.write('put', draft['Location'], payload, tag=draft['ETag'])
        payload['days'][0]['prescriptions'][0]['prescription']['reps'] = 9
        changed = self.write('put', draft['Location'], payload, tag=edited['ETag'])
        self.assertEqual(edited.json()['prescription_id_map'], changed.json()['prescription_id_map'])
        self.assertNotEqual(edited['ETag'], changed['ETag'])
        unchanged = self.write('put', draft['Location'], payload, tag=changed['ETag'])
        self.assertEqual(changed['ETag'], unchanged['ETag'])
        published = self.write('post', draft['Location'] + 'publish/', {}, tag=changed['ETag'])
        copied = self.create_version(plan, previous=published.json()['id'], tag=published['X-Parent-ETag'])
        self.assertEqual(copied.status_code, 201, copied.content)
        for key in ('day_id_map', 'prescription_id_map'):
            old, new = published.json()[key][0], copied.json()[key][0]
            self.assertEqual(old['client_id'], new['client_id'])
            self.assertNotEqual(old['id'], new['id'])
        self.assertEqual(self.write('put', draft['Location'], payload, tag=published['ETag']).status_code, 409)

    def test_publish_checks_current_catalogue_without_remapping(self):
        plan = self.create_plan()
        draft = self.create_version(plan)
        payload = self.draft_payload()
        edited = self.write('put', draft['Location'], payload, tag=draft['ETag'])
        with edit_catalog('Unrelated taxonomy change') as editor:
            from apps.catalogue.models import Equipment
            editor.taxon(Equipment, 'test-equipment', 'Test equipment')
        published = self.write('post', draft['Location'] + 'publish/', {}, tag=edited['ETag'])
        self.assertEqual(published.json()['catalog_revision'], self.catalog_revision)
        copy = self.create_version(plan, previous=published.json()['id'], tag=published['X-Parent-ETag'])
        with edit_catalog('Selected exercise changes') as editor:
            editor.exercise(slug=self.exercise.slug, sport=Sport.objects.get(slug='strength'),
                            modality=Modality.WEIGHTED_REPS, name='Changed synthetic exercise')
        result = self.write('post', copy['Location'] + 'publish/', {}, tag=copy['ETag'])
        self.assertEqual(result.status_code, 409)
        self.assertEqual(result.json()['error']['code'], 'catalog_revision_changed')
        self.assertEqual(self.client.get(copy['Location']).json()['state'], 'DRAFT')
