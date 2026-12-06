from uuid import uuid4

from django.test import TestCase
from drf_spectacular.generators import SchemaGenerator
from jsonschema import Draft7Validator
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.gyms.models import Gym, MembershipPlan


def json_schema(openapi):
    """Translate OpenAPI 3.0's nullable keyword for response validation."""
    if isinstance(openapi, dict):
        result = {key: json_schema(value) for key, value in openapi.items() if key != 'nullable'}
        if openapi.get('nullable'):
            return {'anyOf': [result, {'type': 'null'}]}
        return result
    if isinstance(openapi, list):
        return [json_schema(value) for value in openapi]
    return openapi


class OpenAPIContractTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = User.objects.create_user(username='schema_owner', role=User.Role.OWNER)
        cls.customer = User.objects.create_user(username='schema_customer')
        cls.gym = Gym.objects.create(
            owner=cls.owner, name='Gym', slug='schema-gym', city='Tabriz', address='Test',
            description='Synthetic', starting_price='20.00', status=Gym.Status.APPROVED,
        )
        MembershipPlan.objects.create(gym=cls.gym, title='Day pass', price=12, duration_days=1, is_trial=True)
        specification = SchemaGenerator().get_schema(public=True)
        cls.schema = specification['paths']
        cls.schemas = specification['components']['schemas']

    def test_operation_ids_access_and_path_specific_contracts(self):
        operations = [item for methods in self.schema.values() for item in methods.values()]
        ids = [item['operationId'] for item in operations]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertIn({}, self.schema['/api/v1/gyms/']['get']['security'])
        self.assertNotIn({}, self.schema['/api/v1/customer/home/']['get']['security'])
        self.assertIn('201', self.schema['/api/v1/owner/gyms/']['post']['responses'])
        self.assertEqual(
            set(self.schema['/api/v1/owner/gyms/{gym_id}/']['post']['responses']), {'400', '401', '403'},
        )
        self.assertIn('multipart/form-data', self.schema['/api/gyms/{slug}/images/']['post']['requestBody']['content'])
        csrf = self.schema['/api/v1/auth/register/']['post']['parameters']
        self.assertTrue(any(item['name'] == 'X-CSRFToken' and item['required'] for item in csrf))
        self.assertIn('503', self.schema['/api/ready/']['get']['responses'])
        for action, fields in (
            ('bookings', {'booking_datetime'}),
            ('reviews', {'rating', 'comment'}),
        ):
            request = self.schema[f'/api/v1/gyms/{{slug}}/{action}/']['post']['requestBody']
            self.assertTrue(request['required'])
            self.assertEqual(set(request['content']['application/json']['schema']['required']), fields)
        goal = self.schema['/api/v1/customer/goal/']['patch']['requestBody']
        self.assertTrue(goal['required'])
        self.assertEqual(
            goal['content']['application/json']['schema']['$ref'],
            '#/components/schemas/WorkoutGoalInput',
        )
        self.assertEqual(self.schemas['WorkoutGoalInput']['required'], ['weekly_target'])

    def test_email_password_schema_and_response_reveal_presence_only(self):
        client = APIClient()
        client.force_authenticate(self.customer)
        self.assertEqual(client.get('/api/email/config/').status_code, 403)
        staff = User.objects.create_user(username='schema_staff', is_staff=True)
        client.force_authenticate(staff)
        contract = self.schema['/api/email/config/']['get']['responses']['200']['content']['application/json']['schema']
        self.assertEqual(contract['properties']['EMAIL_HOST_PASSWORD']['enum'], ['SET', 'EMPTY'])
        synthetic = uuid4().hex
        for password, indicator in ((synthetic, 'SET'), ('', 'EMPTY')):
            with self.settings(EMAIL_HOST_PASSWORD=password):
                result = client.get('/api/email/config/')
                self.assertEqual(result.status_code, 200)
                self.assertEqual(result.json()['EMAIL_HOST_PASSWORD'], indicator)
                self.assertNotContains(result, synthetic)
                Draft7Validator(json_schema(contract)).validate(result.json())

    def test_live_responses_match_public_and_role_scoped_schemas(self):
        client = APIClient()
        for path, template, actor in (
            ('/api/v1/gyms/', '/api/v1/gyms/', None),
            ('/api/v1/gyms/schema-gym/', '/api/v1/gyms/{slug}/', None),
            ('/api/v1/customer/home/', '/api/v1/customer/home/', self.customer),
            ('/api/v1/customer/visit/', '/api/v1/customer/visit/', self.customer),
            ('/api/v1/fitness/summary/', '/api/v1/fitness/summary/', self.customer),
            ('/api/v1/owner/dashboard/', '/api/v1/owner/dashboard/', self.owner),
            (f'/api/v1/owner/gyms/{self.gym.pk}/', '/api/v1/owner/gyms/{gym_id}/', self.owner),
        ):
            with self.subTest(path=path):
                client.force_authenticate(actor)
                response = client.get(path)
                self.assertEqual(response.status_code, 200)
                contract = self.schema[template]['get']['responses']['200']['content']['application/json']['schema']
                Draft7Validator(json_schema(contract)).validate(response.json())
