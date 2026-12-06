from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest import skipUnless

from django.db import close_old_connections, connection, connections
from django.test import TransactionTestCase
from django.utils import timezone
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.bookings.models import Booking, GymCheckIn, GymSubscription, GymVisit, Session
from apps.gyms.models import Gym, MembershipPlan


@skipUnless(connection.vendor == 'postgresql', 'Requires PostgreSQL row locking')
class PostgreSQLBookingTests(TransactionTestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username='owner_race', role=User.Role.OWNER)
        self.customer = User.objects.create_user(username='customer_race')
        self.outsider = User.objects.create_user(username='outsider_race', role=User.Role.OWNER)
        self.gym = Gym.objects.create(owner=self.owner, name='Concurrency Gym', slug='concurrency-gym',
                                      city='Tabriz', address='Test', starting_price=20, status=Gym.Status.APPROVED)
        plan = MembershipPlan.objects.create(gym=self.gym, title='Pass', price=20, duration_days=14)
        self.booking = Booking.objects.create(customer=self.customer, gym=self.gym, plan=plan,
                                              booking_datetime=timezone.now())
        self.decisions = f'/api/v1/operations/bookings/{self.booking.pk}/'
        self.client = APIClient()
        self.client.force_authenticate(self.owner)

    def race(self, *commands):
        barrier = Barrier(len(commands), timeout=10)

        def send(command):
            user_id, url, payload = command
            close_old_connections()
            try:
                # Each worker uses a different connection and has a bounded lock wait.
                with connections['default'].cursor() as cursor:
                    cursor.execute("SET lock_timeout = '8s'")
                client = APIClient()
                client.force_authenticate(User.objects.get(pk=user_id))
                barrier.wait()
                return client.post(url, payload, format='json').status_code
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=len(commands)) as pool:
            return list(pool.map(send, commands))

    def decision(self, action):
        return (self.owner.pk, self.decisions, {'action': action})

    def test_confirm_retries_create_one_session_and_membership(self):
        self.assertEqual(self.race(self.decision('confirm'), self.decision('confirm')), [200, 200])
        self.assertEqual(Session.objects.filter(booking=self.booking).count(), 1)
        self.assertEqual(GymSubscription.objects.filter(source_booking=self.booking).count(), 1)

    def test_concurrent_confirmation_and_cancel_leave_no_access(self):
        _, cancel = self.race(self.decision('confirm'), self.decision('cancel'))
        self.assertEqual(cancel, 200)
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.status, Booking.Status.CANCELLED)
        self.assertFalse(Session.objects.filter(booking=self.booking, status=Session.Status.UPCOMING).exists())
        self.assertFalse(GymSubscription.objects.filter(source_booking=self.booking, status=GymSubscription.Status.ACTIVE).exists())
        self.assertEqual(self.race(self.decision('cancel'), self.decision('cancel')), [200, 200])
        self.assertEqual(self.client.post(self.decisions, {'action': 'confirm'}).status_code, 400)

    def test_duplicate_scan_and_concurrent_member_checkout(self):
        self.assertEqual(self.client.post(self.decisions, {'action': 'confirm'}).status_code, 200)
        session = Session.objects.get(booking=self.booking)
        scan = ('/api/v1/owner/check-in/', {'token': str(session.qr_token)})
        self.assertCountEqual(self.race((self.owner.pk, *scan), (self.owner.pk, *scan)), [200, 400])
        visit = GymVisit.objects.get(customer=self.customer)
        checkout = (self.customer.pk, f'/api/v1/customer/visits/{visit.pk}/checkout/', {})
        self.race((self.owner.pk, *scan), checkout)
        visit.refresh_from_db()
        self.assertEqual(visit.status, GymVisit.Status.COMPLETED)
        self.assertEqual(GymCheckIn.objects.filter(session=session).count(), 1)

    def test_other_owner_cannot_modify_or_redeem(self):
        self.assertEqual(self.client.post(self.decisions, {'action': 'confirm'}).status_code, 200)
        session = Session.objects.get(booking=self.booking)
        self.client.force_authenticate(self.outsider)
        self.assertEqual(self.client.post(self.decisions, {'action': 'cancel'}).status_code, 404)
        self.assertEqual(self.client.post('/api/v1/owner/check-in/', {'token': str(session.qr_token)}).status_code, 404)
        session.refresh_from_db()
        self.assertIsNone(session.qr_used_at)
