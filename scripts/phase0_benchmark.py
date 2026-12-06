"""Measure local API query counts on a disposable Django test database."""

import math
import os
from statistics import median
from time import perf_counter

from django.conf import settings
from django.db import connection, transaction
from django.test.utils import CaptureQueriesContext, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.bookings.models import Booking
from apps.gyms.models import Gym, MembershipPlan


def run():
    database = settings.DATABASES['default']
    if (
        settings.IS_PRODUCTION
        or os.environ.get('ENVIRONMENT') != 'test'
        or connection.vendor != 'postgresql'
        or database['HOST'] not in {'localhost', '127.0.0.1'}
        or database['NAME'] != 'phase0_sandbox'
    ):
        raise RuntimeError('Use the dedicated loopback PostgreSQL phase0_sandbox database.')

    with override_settings(ALLOWED_HOSTS=['testserver']), transaction.atomic():
        owner = User.objects.create_user(username='phase0-benchmark-owner', role='OWNER')
        customer = User.objects.create_user(username='phase0-benchmark-customer')
        gyms = Gym.objects.bulk_create([
            Gym(owner=owner, name=f'Gym {index}', slug=f'phase0-gym-{index}',
                city='Tabriz', address='Synthetic', description='Synthetic gym',
                starting_price=20, status='APPROVED')
            for index in range(60)
        ])
        MembershipPlan.objects.bulk_create([
            MembershipPlan(gym=gym, title='Day pass', price=15, duration_days=1, is_trial=True)
            for gym in gyms
        ])
        Booking.objects.bulk_create([
            Booking(customer=customer, gym=gym, booking_datetime=timezone.now())
            for gym in gyms
        ])

        client = APIClient()
        routes = (
            ('Explore page of 1', '/api/v1/gyms/?page_size=1', None),
            ('Explore page of 24', '/api/v1/gyms/?page_size=24', None),
            ('Gym detail', '/api/v1/gyms/phase0-gym-0/', None),
            ('Customer identity', '/api/v1/auth/me/', customer),
            ('Owner dashboard', '/api/v1/owner/dashboard/', owner),
        )
        for label, route, actor in routes:
            client.force_authenticate(actor)
            elapsed = []
            queries = []
            for index in range(23):
                with CaptureQueriesContext(connection) as captured:
                    started = perf_counter()
                    response = client.get(route)
                    duration_ms = (perf_counter() - started) * 1000
                if response.status_code != 200:
                    raise RuntimeError(f'{route}: HTTP {response.status_code}')
                if index >= 3:
                    elapsed.append(duration_ms)
                    queries.append(len(captured))
            p95 = sorted(elapsed)[math.ceil(len(elapsed) * .95) - 1]
            print(f'{label}: median {median(elapsed):.2f} ms, p95 {p95:.2f} ms, queries {min(queries)}-{max(queries)}')
        transaction.set_rollback(True)


run()
