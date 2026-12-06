from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier, Event
from unittest import skipUnless
from unittest.mock import patch

from django.db import close_old_connections, connection, connections, transaction
from django.shortcuts import get_object_or_404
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

    def test_refresh_and_redemption_share_the_membership_lock(self):
        self.assertEqual(self.client.post(self.decisions, {'action': 'confirm'}).status_code, 200)
        subscription = GymSubscription.objects.get(source_booking=self.booking)
        old_token = str(subscription.current_qr_token)
        scan = (self.owner.pk, '/api/v1/owner/check-in/', {'token': old_token})
        refresh = (self.customer.pk, f'/api/v1/customer/memberships/{subscription.pk}/refresh/', {})
        refreshed, scanned = self.race(refresh, scan)
        self.assertEqual(refreshed, 200)
        self.assertIn(scanned, {200, 404})
        subscription.refresh_from_db()
        self.assertNotEqual(str(subscription.current_qr_token), old_token)
        self.assertEqual(self.client.post(scan[1], scan[2]).status_code, 404)
        self.assertEqual(GymCheckIn.objects.filter(subscription=subscription).count(), int(scanned == 200))

    def test_distinct_valid_session_credentials_cannot_credit_the_same_visit(self):
        second = Booking.objects.create(
            customer=self.customer, gym=self.gym, booking_datetime=self.booking.booking_datetime + timedelta(minutes=5),
        )
        self.assertEqual(self.client.post(self.decisions, {'action': 'confirm'}).status_code, 200)
        self.assertEqual(self.client.post(f'/api/v1/operations/bookings/{second.pk}/', {'action': 'confirm'}).status_code, 200)
        sessions = list(Session.objects.filter(booking__in=[self.booking, second]))
        scans = tuple((self.owner.pk, '/api/v1/owner/check-in/', {'token': str(item.qr_token)}) for item in sessions)
        self.assertCountEqual(self.race(*scans), [200, 400])
        visit = GymVisit.objects.get(customer=self.customer)
        self.assertEqual(GymCheckIn.objects.get(customer=self.customer).session_id, visit.session_id)
        self.assertEqual(Session.objects.filter(pk__in=[item.pk for item in sessions], qr_used_at__isnull=False).count(), 1)

    def test_membership_entry_racing_checkout_leaves_consistent_visits(self):
        self.assertEqual(self.client.post(self.decisions, {'action': 'confirm'}).status_code, 200)
        subscription = GymSubscription.objects.get(source_booking=self.booking)
        scan = (self.owner.pk, '/api/v1/owner/check-in/', {'token': str(subscription.current_qr_token)})
        self.assertEqual(self.client.post(scan[1], scan[2]).status_code, 200)
        first = GymVisit.objects.get(customer=self.customer)
        checkout = (self.customer.pk, f'/api/v1/customer/visits/{first.pk}/checkout/', {})
        self.assertEqual(self.race(scan, checkout), [200, 200])
        first.refresh_from_db()
        self.assertEqual(first.status, GymVisit.Status.COMPLETED)
        active = GymVisit.objects.filter(customer=self.customer, status=GymVisit.Status.ACTIVE).count()
        self.assertLessEqual(active, 1)
        self.assertEqual(GymCheckIn.objects.filter(subscription=subscription).count(), 1 + active)

    def test_revoked_role_is_checked_inside_booking_transaction(self):
        reached_booking_lock = Event()

        def lock_booking(*args, **kwargs):
            reached_booking_lock.set()
            return get_object_or_404(*args, **kwargs)

        def approve():
            try:
                with connections['default'].cursor() as cursor:
                    cursor.execute("SET lock_timeout = '8s'")
                return self.client.post(self.decisions, {'action': 'confirm'}).status_code
            finally:
                connections.close_all()

        with patch('apps.api.operations_views.get_object_or_404', side_effect=lock_booking):
            with ThreadPoolExecutor(max_workers=1) as pool:
                with transaction.atomic():
                    Booking.objects.select_for_update().get(pk=self.booking.pk)
                    result = pool.submit(approve)
                    self.assertTrue(reached_booking_lock.wait(5))
                    User.objects.filter(pk=self.owner.pk).update(role=User.Role.CUSTOMER)
                self.assertEqual(result.result(timeout=10), 403)
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.status, Booking.Status.PENDING)
        self.assertFalse(Session.objects.filter(booking=self.booking).exists())

    def test_partial_issuance_rolls_back_before_retry(self):
        self.client.raise_request_exception = False
        with patch.object(GymSubscription.objects, 'get_or_create', side_effect=RuntimeError('synthetic issuance failure')):
            self.assertEqual(self.client.post(self.decisions, {'action': 'confirm'}).status_code, 500)
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.status, Booking.Status.PENDING)
        self.assertFalse(Session.objects.filter(booking=self.booking).exists())
        self.assertFalse(GymSubscription.objects.filter(source_booking=self.booking).exists())
        self.assertEqual(self.client.post(self.decisions, {'action': 'confirm'}).status_code, 200)
        self.assertEqual(GymSubscription.objects.filter(source_booking=self.booking).count(), 1)
