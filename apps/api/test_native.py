from django.contrib.auth import get_user_model
from django.core import mail
from django.core.cache import cache
from django.test import Client, TestCase, override_settings

from apps.fitness.models import WorkoutGoal
from apps.systemlogs.models import SystemLog


@override_settings(SECURE_SSL_REDIRECT=False, ALLOWED_HOSTS=['testserver'])
class NativeRegistrationTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client = Client(enforce_csrf_checks=True)
        self.payload = {
            'username': 'native_customer',
            'email': 'native@example.com',
            'role': 'CUSTOMER',
            'password1': 'Excellent-Native-Password-428!',
            'password2': 'Excellent-Native-Password-428!',
        }

    def tearDown(self):
        cache.clear()

    def signup(self, **changes):
        token = self.client.get('/api/v1/auth/csrf/', secure=True).json()['csrfToken']
        return self.client.post(
            '/api/v1/auth/register/', {**self.payload, **changes},
            content_type='application/json', secure=True,
            HTTP_X_CSRFTOKEN=token, HTTP_ORIGIN='https://testserver',
        )

    def test_registration_requires_csrf_even_for_anonymous_users(self):
        response = self.client.post('/api/v1/auth/register/', self.payload,
                                    content_type='application/json', secure=True)
        self.assertEqual(response.status_code, 403)
        self.assertFalse(get_user_model().objects.filter(username='native_customer').exists())

    def test_valid_signup_creates_user_and_authenticated_session(self):
        self.client.get('/api/v1/auth/csrf/', secure=True)
        old_csrf = self.client.cookies['csrftoken'].value
        response = self.signup()
        self.assertEqual(response.status_code, 201, response.content)
        payload = response.json()
        self.assertTrue(payload['ok'])
        self.assertEqual(payload['user']['username'], 'native_customer')
        self.assertEqual(payload['user']['role'], 'CUSTOMER')
        user = get_user_model().objects.get(username='native_customer')
        self.assertTrue(user.check_password(self.payload['password1']))
        self.assertFalse(user.is_staff)
        self.assertFalse(user.is_superuser)
        self.assertNotEqual(self.client.cookies['csrftoken'].value, old_csrf)
        me = self.client.get('/api/v1/auth/me/', secure=True).json()
        self.assertTrue(me['authenticated'])
        self.assertEqual(me['user']['id'], user.id)
        self.assertTrue(SystemLog.objects.filter(event='user_registered', actor=user).exists())
        self.assertEqual(mail.outbox[0].to, ['native@example.com'])

    def test_signup_preserves_public_owner_role(self):
        response = self.signup(role='OWNER')
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(response.json()['user']['role'], 'OWNER')

    def test_public_signup_cannot_select_an_operator_or_trainer_role(self):
        for role in ['ADMIN', 'TRAINER']:
            with self.subTest(role=role):
                response = self.signup(role=role)
                self.assertEqual(response.status_code, 400, response.content)
                self.assertIn('role', response.json()['errors'])
        self.assertFalse(get_user_model().objects.filter(username='native_customer').exists())

    def test_extra_privilege_flags_cannot_promote_a_public_account(self):
        response = self.signup(is_staff=True, is_superuser=True)
        self.assertEqual(response.status_code, 201, response.content)
        user = get_user_model().objects.get(username='native_customer')
        self.assertFalse(user.is_staff)
        self.assertFalse(user.is_superuser)

    def test_duplicate_username_returns_validation_error(self):
        get_user_model().objects.create_user(username='native_customer', password='existing-password')
        response = self.signup()
        self.assertEqual(response.status_code, 400, response.content)
        self.assertIn('username', response.json()['errors'])
        self.assertEqual(get_user_model().objects.filter(username='native_customer').count(), 1)

    def test_signup_uses_existing_password_strength_and_confirmation_rules(self):
        for changes in [{'password2': 'different'}, {'password1': '123', 'password2': '123'}]:
            with self.subTest(changes=changes):
                response = self.signup(**changes)
                self.assertEqual(response.status_code, 400, response.content)
                self.assertIn('password2', response.json()['errors'])
        self.assertFalse(get_user_model().objects.filter(username='native_customer').exists())

    def test_signup_rejects_a_foreign_origin(self):
        token = self.client.get('/api/v1/auth/csrf/', secure=True).json()['csrfToken']
        response = self.client.post('/api/v1/auth/register/', self.payload,
                                    content_type='application/json', secure=True,
                                    HTTP_X_CSRFTOKEN=token, HTTP_ORIGIN='https://example.net')
        self.assertEqual(response.status_code, 403)

    def test_refreshed_csrf_after_registration_authorizes_native_mutations(self):
        response = self.signup()
        self.assertEqual(response.status_code, 201, response.content)
        token = self.client.get('/api/v1/auth/csrf/', secure=True).json()['csrfToken']
        response = self.client.patch('/api/v1/customer/goal/', {'weekly_target': 5},
                                     content_type='application/json', secure=True,
                                     HTTP_X_CSRFTOKEN=token, HTTP_ORIGIN='https://testserver')
        self.assertEqual(response.status_code, 200, response.content)
        summary = self.client.get('/api/v1/fitness/summary/', secure=True).json()
        self.assertEqual(summary['weekly_target'], 5)


@override_settings(SECURE_SSL_REDIRECT=False, ALLOWED_HOSTS=['testserver'])
class NativeWorkoutGoalTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username='goal_customer', password='test-password')
        self.other = get_user_model().objects.create_user(username='other_customer', password='test-password')
        self.goal = WorkoutGoal.objects.create(user=self.user, weekly_target=3)
        self.other_goal = WorkoutGoal.objects.create(user=self.other, weekly_target=4)
        self.client.force_login(self.user)

    def patch(self, payload):
        return self.client.patch('/api/v1/customer/goal/', payload, content_type='application/json')

    def test_weekly_goal_changes_only_the_authenticated_user(self):
        response = self.patch({'weekly_target': 7, 'user': self.other.id})
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()['weekly_target'], 7)
        self.goal.refresh_from_db()
        self.other_goal.refresh_from_db()
        self.assertEqual(self.goal.weekly_target, 7)
        self.assertEqual(self.other_goal.weekly_target, 4)

    def test_weekly_goal_accepts_the_upper_boundary(self):
        response = self.patch({'weekly_target': 14})
        self.assertEqual(response.status_code, 200, response.content)
        self.goal.refresh_from_db()
        self.assertEqual(self.goal.weekly_target, 14)

    def test_invalid_weekly_goals_do_not_change_the_saved_goal(self):
        invalid = [{}, *[{'weekly_target': value} for value in (0, -1, 15, 2.5, True, None, 'invalid')]]
        for payload in invalid:
            with self.subTest(payload=payload):
                response = self.patch(payload)
                self.assertEqual(response.status_code, 400, response.content)
                self.goal.refresh_from_db()
                self.assertEqual(self.goal.weekly_target, 3)

    def test_goal_requires_authentication(self):
        self.client.logout()
        response = self.patch({'weekly_target': 7})
        self.assertIn(response.status_code, [401, 403])
        self.goal.refresh_from_db()
        self.assertEqual(self.goal.weekly_target, 3)

    def test_goal_requires_csrf_for_session_authentication(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)
        response = client.patch('/api/v1/customer/goal/', {'weekly_target': 7},
                                content_type='application/json', secure=True,
                                HTTP_ORIGIN='https://testserver')
        self.assertEqual(response.status_code, 403)
