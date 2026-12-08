from base64 import b64encode

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import TestCase, override_settings

from apps.accounts.generation import GenerationRejected, account_write, rotate_generation

from .models import CurrentCatalog, Equipment, ExerciseAsset, Modality, MuscleGroup, Sport
from .services import edit_catalog


@override_settings(T1_CATALOGUE_ENABLED=True)
class CatalogueContractTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username='catalogue_reader')
        self.client.force_login(self.user)

    def test_revision_requires_a_session_and_is_private(self):
        self.client.logout()
        response = self.client.get('/api/v2/catalog/revision/')
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json()['error']['code'], 'authentication_required')
        self.user.set_password('v2-basic-test')
        self.user.save(update_fields=['password'])
        credentials = b64encode(b'catalogue_reader:v2-basic-test').decode()
        self.assertEqual(
            self.client.get('/api/v2/catalog/revision/', HTTP_AUTHORIZATION=f'Basic {credentials}').status_code, 401,
        )
        self.client.force_login(self.user)
        response = self.client.get('/api/v2/catalog/revision/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Cache-Control'], 'private, no-store')
        self.assertIn('X-Request-ID', response)
        self.assertIsInstance(response.json()['catalog_revision'], str)

    def test_account_foundation_is_per_user_and_defaults_to_berlin(self):
        other = get_user_model().objects.create_user(username='other_catalogue_reader')
        self.assertEqual(self.user.athlete_preference.reporting_timezone, 'Europe/Berlin')
        self.assertEqual(self.user.athlete_preference.data_generation.version, 4)
        self.assertNotEqual(self.user.athlete_preference.data_generation, other.athlete_preference.data_generation)

    def test_later_preferences_route_is_not_enabled(self):
        self.assertEqual(self.client.get('/api/v2/account/preferences/').status_code, 404)

    def test_flag_is_disabled_by_default(self):
        with override_settings(T1_CATALOGUE_ENABLED=False):
            self.assertEqual(self.client.get('/api/v2/catalog/revision/').status_code, 404)

    def test_revision_and_cursor_are_pinned_to_actor_filters_and_view(self):
        path = '/api/v2/sports/'
        first = self.client.get(path, {'limit': 1}).json()
        cursor = first['next_cursor']
        second = self.client.get(path, {'limit': 1, 'cursor': cursor}).json()
        self.assertNotEqual(first['items'][0]['id'], second['items'][0]['id'])
        for path_to_test, token in [(path, cursor + 'tampered'), ('/api/v2/equipment/', cursor)]:
            response = self.client.get(path_to_test, {'limit': 1, 'cursor': token})
            self.assertEqual(response.status_code, 400)
            self.assertEqual(response.json()['error']['code'], 'invalid_cursor')
        other = get_user_model().objects.create_user(username='other_cursor_user')
        self.client.force_login(other)
        self.assertEqual(self.client.get(path, {'limit': 1, 'cursor': cursor}).status_code, 400)
        self.client.force_login(self.user)
        with edit_catalog('Curated taxonomy edit') as edit:
            edit.taxon(Sport, 'strength', 'Strength training')
        current = self.client.get('/api/v2/catalog/revision/').json()['catalog_revision']
        for selector in ({'catalog_revision': first['catalog_revision']}, {'cursor': cursor, 'limit': 1}):
            response = self.client.get(path, selector)
            self.assertEqual(response.status_code, 409)
            self.assertEqual(response.json()['error']['meta'], {'current_revision': current})

    def test_detail_and_filter_contract(self):
        sport = Sport.objects.get(slug='strength')
        with edit_catalog('Synthetic test catalogue') as edit:
            chest = edit.taxon(MuscleGroup, 'chest', 'Chest', region_slug='torso', regions=(('front', 'chest'),))
            arms = edit.taxon(MuscleGroup, 'arms', 'Arms')
            bar = edit.taxon(Equipment, 'bar', 'Bar')
            bench = edit.taxon(Equipment, 'bench', 'Bench')
            asset = edit.asset(kind=ExerciseAsset.Kind.ILLUSTRATION, bundle_key='test.only', alt_text='Test only',
                              license_code='Fixture-only', access=ExerciseAsset.Access.PUBLIC)
            press = edit.exercise(slug='press', sport=sport, modality=Modality.WEIGHTED_REPS, name='Bench press',
                                  muscles=((chest, True), (arms, False)), equipment=(bar, bench), assets=(asset,))
            curl = edit.exercise(slug='curl', sport=sport, modality=Modality.WEIGHTED_REPS, name='Curl',
                                 muscles=((arms, True),), equipment=(bar,))
        detail = f'/api/v2/exercises/{press.pk}/'
        original = self.client.get(detail).json()
        self.assertEqual(original['equipment_ids'], [str(bar.pk), str(bench.pk)])
        self.assertEqual(original['asset_refs'][0]['id'], str(asset.identity_id))
        anatomy = self.client.get('/api/v2/muscle-groups/').json()['items']
        self.assertEqual(anatomy[1]['anatomy_regions'], [{'view': 'front', 'key': 'chest'}])
        path = '/api/v2/exercises/'
        for query, expected in (
            ({'muscle': [chest.pk, arms.pk]}, ['curl', 'press']),
            ({'muscle': arms.pk, 'primary_only': 'true'}, ['curl']),
            ({'equipment': [bench.pk, bar.pk, bar.pk]}, ['press']),
            ({'q': ' BeNcH ', 'sport': 'strength'}, ['press']),
            ({'equipment': 2**63 - 1}, []),
            ({'muscle': [chest.pk, 2**63 - 1]}, []),
        ):
            with self.subTest(query=query):
                response = self.client.get(path, query)
                self.assertEqual(response.status_code, 200, response.content)
                self.assertEqual([item['slug'] for item in response.json()['items']], expected)

        for query in ('?limit=1&limit=2', '?muscle=01', '?muscle=9223372036854775808', '?primary_only=true',
                      '?primary_only=false', '?unknown=1'):
            self.assertEqual(self.client.get(path + query).status_code, 400)
        with edit_catalog('Revise and revoke') as edit:
            edit.exercise(slug='press', sport=sport, modality=Modality.WEIGHTED_REPS, name='Updated bench press')
            edit.revoke_asset(asset.identity_id)
            edit.archive_exercise(press.pk)
        with self.assertRaises(ValidationError), edit_catalog('Reject stale asset object') as edit:
            edit.exercise(slug='new-press', sport=sport, modality=Modality.WEIGHTED_REPS, name='New press', assets=(asset,))
        self.assertEqual(self.client.get(path).json()['items'][0]['slug'], 'curl')
        self.assertEqual(self.client.get(detail).json()['name'], 'Updated bench press')
        historical = self.client.get(detail, {'exercise_revision_id': original['exercise_revision_id']}).json()
        self.assertEqual(historical['name'], 'Bench press')
        self.assertFalse(historical['active'])
        self.assertEqual(historical['asset_refs'], [])
        self.assertEqual(historical['catalog_revision'], original['catalog_revision'])
        self.assertEqual(self.client.get(detail, {'exercise_revision_id': curl.current_revision_id}).status_code, 404)
        self.assertEqual(self.client.get(detail, {'exercise_revision_id': 2**63 - 1}).status_code, 409)
        self.assertEqual(self.client.get(detail, {'exercise_revision_id': 1, 'catalog_revision': 1}).status_code, 400)

    def test_edit_failures_do_not_advance_the_pointer(self):
        revision = CurrentCatalog.objects.get().revision_id
        with self.assertRaises(ValidationError), edit_catalog('Invalid cycle') as edit:
            parent = edit.taxon(MuscleGroup, 'parent', 'Parent')
            child = edit.taxon(MuscleGroup, 'child', 'Child', parent=parent)
            edit.taxon(MuscleGroup, 'parent', 'Parent', parent=child)
        self.assertFalse(MuscleGroup.objects.exists())
        self.assertEqual(CurrentCatalog.objects.get().revision_id, revision)


class GenerationTests(TestCase):
    def test_blocks_stale_invalid_and_blocked_writes_and_rolls_back_reset(self):
        user = get_user_model().objects.create_user(username='generation-test')
        old = str(user.athlete_preference.data_generation)
        with self.assertRaises(RuntimeError), rotate_generation(user.pk):
            raise RuntimeError('Abort reset')
        with account_write(user.pk, old):
            pass
        with rotate_generation(user.pk) as preference:
            new = str(preference.data_generation)
        with self.assertRaises(GenerationRejected) as stale, account_write(user.pk, old):
            self.fail('Stale generation must never reach receipt or domain writes.')
        self.assertEqual(stale.exception.code, 'data_generation_changed')
        with self.assertRaises(GenerationRejected) as invalid, account_write(user.pk, None):
            self.fail('Missing generation must never reach receipt or domain writes.')
        self.assertEqual(invalid.exception.code, 'validation_error')
        with account_write(user.pk, new) as preference:
            preference.write_blocked = True
            preference.save(update_fields=['write_blocked'])
        with self.assertRaises(GenerationRejected), account_write(user.pk, new):
            self.fail('Blocked account must never reach receipt or domain writes.')
