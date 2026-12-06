import logging
from datetime import timedelta
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

from django.test import SimpleTestCase, TestCase
from django.utils import timezone

from apps.accounts.models import User
from apps.bookings.models import GymSubscription
from apps.gyms.models import Gym

from .models import SystemLog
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


class QRCredentialResponseTests(TestCase):
    def test_synthetic_credential_is_private_and_absent_from_application_events(self):
        member = User.objects.create_user(username='qr_member')
        owner = User.objects.create_user(username='qr_owner', role=User.Role.OWNER)
        gym = Gym.objects.create(
            owner=owner, name='Gym', slug='qr-test', address='Test', city='Test',
            starting_price=1, status=Gym.Status.PENDING,
        )
        today = timezone.localdate()
        membership = GymSubscription.objects.create(
            customer=member, gym=gym, start_date=today, end_date=today + timedelta(days=1),
        )
        token = str(membership.current_qr_token)
        checkin = f'/bookings/memberships/check-in/{token}/'
        with self.settings(LOG_ALL_REQUESTS=True):
            redirect = self.client.get(checkin)
            self.assertEqual(redirect.status_code, 302)
            self.assertEqual(parse_qs(urlsplit(redirect['Location']).query).get('next'), [checkin])
            self.assertIn('no-store', redirect['Cache-Control'])
            self.assertEqual(redirect['Referrer-Policy'], 'no-referrer')
            self.client.force_login(member)
            visit = self.client.get('/api/v1/customer/visit/')
            self.assertContains(visit, token)
            self.assertIn('no-store', visit['Cache-Control'])
            self.assertEqual(visit['Referrer-Policy'], 'no-referrer')
            self.client.force_login(owner)
            response = self.client.post('/api/v1/owner/check-in/', {'token': token})
            self.assertNotContains(response, token, status_code=400)
            self.assertIn('no-store', response['Cache-Control'])
        events = SystemLog.objects.filter(event='http_response').values('path', 'message', 'metadata')
        self.assertTrue(events)
        self.assertNotIn(token, repr(list(events)))
