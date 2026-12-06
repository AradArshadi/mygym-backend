"""Seed and verify a recovery rehearsal on dedicated local PostgreSQL databases."""

import hashlib
import json
from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.db import connection, transaction
from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.bookings.models import Booking, GymCheckIn, GymSubscription, GymVisit, Session
from apps.fitness.models import WorkoutGoal, WorkoutLog
from apps.gyms.models import Facility, Gym, GymImage, MembershipPlan, TrainerProfile
from apps.notifications.models import Notification
from apps.reviews.models import Favorite, Review


def verify_database(*allowed):
    database = settings.DATABASES['default']
    if (
        settings.IS_PRODUCTION or settings.ENVIRONMENT != 'test' or connection.vendor != 'postgresql'
        or database['HOST'] not in {'localhost', '127.0.0.1'}
        or database['NAME'] not in allowed
    ):
        raise RuntimeError('Use explicit test settings and the disposable loopback recovery databases.')


def seed():
    verify_database('phase01_source')
    with transaction.atomic():
        if User.objects.exists() or Gym.objects.exists():
            raise RuntimeError('The source database must be freshly migrated and empty.')
        users = {
            key: User.objects.create_user(username=f'recovery_{key}', role=role)
            for key, role in (
                ('owner', User.Role.OWNER), ('other_owner', User.Role.OWNER), ('trainer', User.Role.TRAINER),
                ('alice', User.Role.CUSTOMER), ('bob', User.Role.CUSTOMER),
            )
        }
        gyms = [
            Gym.objects.create(
                owner=users[key], name=f'Recovery {key}', slug=f'recovery-{key}', description='Synthetic',
                city='Tabriz', address='Synthetic', starting_price=Decimal('120.25'), status=Gym.Status.APPROVED,
            ) for key in ('owner', 'other_owner')
        ]
        gym, other_gym = gyms
        gym.facilities.add(Facility.objects.create(name='Weights'))
        photo = 'https://example.invalid/recovery/photo.png'
        GymImage.objects.create(gym=gym, external_url=photo, source='owner_upload', is_cover=True, remote_width=640)
        GymImage.objects.create(gym=other_gym, external_url='https://example.invalid/recovery/other.png')
        trainer = TrainerProfile.objects.create(user=users['trainer'], gym=gym, bio='Synthetic', specialties='Strength')
        plan = MembershipPlan.objects.create(gym=gym, title='Historical membership', price=Decimal('1250.75'), duration_days=30)
        MembershipPlan.objects.create(gym=gym, title='One-time visit', price=Decimal('150.50'), duration_days=1, is_trial=True)
        now = timezone.now()
        today = timezone.localdate(now)
        alice, bob = users['alice'], users['bob']
        confirmed = Booking.objects.create(
            customer=alice, gym=gym, plan=plan, trainer=trainer, booking_datetime=now-timedelta(days=10),
            status=Booking.Status.CONFIRMED, payment_status='NOT_REQUIRED',
        )
        for offset, state in enumerate((Booking.Status.PENDING, Booking.Status.REJECTED, Booking.Status.CANCELLED), 1):
            Booking.objects.create(customer=bob, gym=gym, booking_datetime=now+timedelta(days=offset), status=state)
        prior = confirmed.booking_datetime
        session = Session.objects.create(
            booking=confirmed, customer=alice, gym=gym, start_time=prior, end_time=prior+timedelta(hours=1),
            status=Session.Status.COMPLETED, checked_in_at=prior, qr_used_at=prior,
        )
        membership = GymSubscription.objects.create(
            customer=alice, gym=gym, plan=plan, source_booking=confirmed, start_date=today-timedelta(days=10),
            end_date=today+timedelta(days=20),
        )
        GymSubscription.objects.create(
            customer=bob, gym=gym, plan=plan, start_date=today-timedelta(days=45),
            end_date=today-timedelta(days=15), status=GymSubscription.Status.EXPIRED,
        )
        GymVisit.objects.create(
            customer=alice, gym=gym, session=session, status=GymVisit.Status.COMPLETED,
            entry_method=GymVisit.EntryMethod.SESSION_QR, checked_in_at=prior,
            checked_out_at=prior+timedelta(hours=1), checked_in_by=users['owner'], checked_out_by=alice,
        )
        GymVisit.objects.create(
            customer=alice, gym=gym, subscription=membership, entry_method=GymVisit.EntryMethod.MEMBERSHIP_QR,
            checked_in_by=users['owner'],
        )
        GymCheckIn.objects.create(customer=alice, gym=gym, session=session, checkin_type=GymCheckIn.CheckInType.SESSION)
        GymCheckIn.objects.create(customer=alice, gym=gym, subscription=membership, checkin_type=GymCheckIn.CheckInType.MEMBERSHIP)
        Review.objects.create(user=alice, gym=gym, rating=5, comment='Synthetic historical review')
        Favorite.objects.create(user=alice, gym=gym)
        WorkoutGoal.objects.create(user=alice, weekly_target=4)
        WorkoutLog.objects.create(user=alice, title='Historical strength', duration_minutes=55, logged_at=prior)
        WorkoutLog.objects.create(user=bob, title='Private workout', duration_minutes=25)
        Notification.objects.create(recipient=alice, sender=users['owner'], title='Historic booking', message='Synthetic')
    print('Seeded representative historical fixture.')


def manifest():
    verify_database('phase01_source', 'phase01_restore')
    tables = {}
    with connection.cursor() as cursor:
        cursor.execute("SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY tablename")
        for (table,) in cursor.fetchall():
            name = connection.ops.quote_name(table)
            cursor.execute(f'SELECT to_jsonb(row)::text FROM public.{name} AS row ORDER BY 1')
            digest = hashlib.sha256()
            count = 0
            for (record,) in cursor:
                digest.update(record.encode('utf-8') + b'\n')
                count += 1
            tables[table] = {'rows': count, 'sha256': digest.hexdigest()}
        cursor.execute(
            "SELECT conrelid::regclass::text, conname, pg_get_constraintdef(oid), convalidated "
            "FROM pg_constraint WHERE connamespace = 'public'::regnamespace ORDER BY 1, 2"
        )
        constraints = cursor.fetchall()
    fingerprint = hashlib.sha256(json.dumps(constraints, sort_keys=True).encode()).hexdigest()
    print(json.dumps({'tables': tables, 'constraints': len(constraints), 'constraint_sha256': fingerprint}, sort_keys=True))


def verify_restored_api():
    verify_database('phase01_restore')
    alice = User.objects.get(username='recovery_alice')
    bob = User.objects.get(username='recovery_bob')
    owner = User.objects.get(username='recovery_owner')
    other_owner = User.objects.get(username='recovery_other_owner')
    gym = Gym.objects.get(slug='recovery-owner')
    confirmed = Booking.objects.get(customer=alice, status=Booking.Status.CONFIRMED)
    membership = GymSubscription.objects.get(source_booking=confirmed)
    assert membership.is_active and membership.qr_is_fresh
    assert GymSubscription.objects.get(customer=bob).status == GymSubscription.Status.EXPIRED
    assert confirmed.session.qr_used_at and confirmed.session.status == Session.Status.COMPLETED
    assert confirmed.plan.price == Decimal('1250.75') and confirmed.payment_status == 'NOT_REQUIRED'
    assert User.objects.get(username='recovery_trainer').trainer_profile.gym_id == gym.pk
    assert set(Booking.objects.values_list('status', flat=True)) == set(Booking.Status.values)
    with override_settings(ALLOWED_HOSTS=['testserver']), transaction.atomic():
        client = APIClient()

        def check(method, path, code=200, **kwargs):
            response = getattr(client, method)(path, **kwargs)
            if response.status_code != code:
                raise RuntimeError(f'{method} {path}: expected {code}, received {response.status_code}')
            return response.json()

        detail = check('get', '/api/v1/gyms/recovery-owner/')
        assert detail['images'][0]['url'] == 'https://example.invalid/recovery/photo.png'
        assert {plan['price'] for plan in detail['plans']} == {'1250.75', '150.50'}
        client.force_authenticate(alice)
        assert check('get', '/api/v1/auth/me/')['user']['id'] == alice.pk
        assert check('get', '/api/v1/customer/bookings/')['results'][0]['id'] == confirmed.pk
        access = check('get', '/api/v1/customer/visit/')
        assert access['active_memberships'][0]['id'] == membership.pk
        visit_id = access['active_visit']['id']
        assert check('get', '/api/v1/fitness/workouts/')['results'][0]['title'] == 'Historical strength'
        assert len(check('get', '/api/v1/customer/notifications/')['results']) == 1
        client.force_authenticate(bob)
        check('post', f'/api/v1/customer/visits/{visit_id}/checkout/', 404)
        assert check('get', '/api/v1/fitness/workouts/')['results'][0]['title'] == 'Private workout'
        client.force_authenticate(other_owner)
        check('get', f'/api/v1/owner/dashboard/?gym_id={gym.pk}', 404)
        check('post', '/api/v1/owner/check-in/', 404, data={'token': str(membership.current_qr_token)}, format='json')
        client.force_authenticate(owner)
        check('get', f'/api/v1/owner/dashboard/?gym_id={gym.pk}')
        check('post', '/api/v1/owner/check-in/', 400, data={'token': str(confirmed.session.qr_token)}, format='json')
        transaction.set_rollback(True)
    print('Restored data passed API and permission checks.')
