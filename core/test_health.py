from unittest.mock import patch

from django.db import OperationalError
from django.test import TestCase


class HealthTests(TestCase):
    def test_public_probes_return_minimal_uncached_responses(self):
        for path in ('/api/health/', '/api/ready/'):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json(), {'status': 'ok'})
                self.assertIn('no-store', response['Cache-Control'])
                self.assertEqual(self.client.post(path).status_code, 405)

    def test_readiness_does_not_expose_database_errors(self):
        with patch('core.health.connection.cursor', side_effect=OperationalError('private database details')):
            response = self.client.get('/api/ready/')
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json(), {'status': 'unavailable'})
