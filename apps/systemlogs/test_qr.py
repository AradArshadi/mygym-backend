import logging
from uuid import uuid4

from django.test import SimpleTestCase

from .qr import RedactQRLogFilter, redact_qr_path


class QRProtectionTests(SimpleTestCase):
    def test_legacy_qr_redirect_and_invalid_path_are_private(self):
        token = str(uuid4())
        for path in (
            f'/bookings/sessions/check-in/{token}/',
            f'/accounts/login/?next=%2Fbookings%2Fmemberships%2Fcheck-in%2F{token}%2F',
            '/bookings/sessions/check-in/invalid/',
        ):
            with self.subTest(path=path.split('?')[0]):
                response = self.client.get(path)
                self.assertIn('no-store', response['Cache-Control'])
                self.assertEqual(response['Referrer-Policy'], 'no-referrer')
                self.assertIn('noindex', response['X-Robots-Tag'])

    def test_handler_redacts_credentials_in_formatted_access_logs(self):
        token = str(uuid4())
        for path in (
            f'/bookings/sessions/check-in/{token}/',
            f'/accounts/login/?next=%2Fbookings%2Fmemberships%2Fcheck-in%2F{token}%2F',
        ):
            record = logging.LogRecord('django.server', logging.INFO, '', 1, '"GET %s HTTP/1.1" 302', (path,), None)
            self.assertTrue(RedactQRLogFilter().filter(record))
            self.assertIn('[redacted]', record.getMessage())
            self.assertNotIn(token, record.getMessage())
        self.assertEqual(redact_qr_path('/api/v1/gyms/'), '/api/v1/gyms/')
