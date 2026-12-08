from datetime import timedelta

from django.test import TestCase
from django.utils import timezone
from drf_spectacular.generators import SchemaGenerator
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.bookings.models import Booking, GymSubscription, Session
from apps.gyms.models import Facility, Gym, GymImage, MembershipPlan, TrainerProfile
from apps.reviews.models import Review


class ExploreContractTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = User.objects.create_user(username='owner', role='OWNER')
        cls.customer = User.objects.create_user(username='customer')
        cls.other = User.objects.create_user(username='other')
        cls.gym = Gym.objects.create(owner=cls.owner, name='Gym', slug='gym',
                                     starting_price='25.00', status=Gym.Status.APPROVED)
        cls.hidden = Gym.objects.create(owner=cls.owner, name='Hidden', slug='hidden',
                                        starting_price='20.00', status=Gym.Status.PENDING)
        cls.trial = MembershipPlan.objects.create(gym=cls.gym, title='Trial', price=5, duration_days=1, is_trial=True)
        cls.foreign = MembershipPlan.objects.create(gym=cls.hidden, title='Other', price=5, duration_days=1)

    def setUp(self):
        self.api = APIClient()

    def test_public_detail_with_and_without_gallery(self):
        detail = self.api.get('/api/v1/gyms/gym/').json()
        self.assertEqual(detail['starting_price'], '25.00')
        self.assertIsNone(detail['latitude'])
        self.assertIsNone(detail['longitude'])
        self.assertEqual((detail['cover_image'], detail['images'], detail['reviews']), ('', [], []))
        self.assertEqual(detail['rating'], 0)
        self.assertTrue(detail['plans'][0]['is_trial'])
        hours = detail['popular_times']['hours']
        self.assertEqual([hour['hour'] for hour in hours], list(range(24)))
        self.assertTrue(all(hour['count'] == 0 and not hour['is_peak'] for hour in hours))
        image = GymImage.objects.create(gym=self.gym, external_url='https://example.test/gym.png', is_cover=True)
        self.gym.facilities.add(Facility.objects.create(name='Parking'))
        trainer = TrainerProfile.objects.create(
            user=User.objects.create_user(username='trainer', role='TRAINER'),
            gym=self.gym, specialties='Strength, Mobility', hourly_rate=None,
        )
        detail = self.api.get('/api/v1/gyms/gym/').json()
        self.assertEqual(detail['images'][0]['id'], image.id)
        self.assertEqual(detail['cover_image'], image.external_url)
        self.assertEqual(detail['facilities'][0]['name'], 'Parking')
        self.assertEqual(detail['trainers'][0]['id'], trainer.id)
        self.assertEqual(detail['trainers'][0]['specialties'], ['Strength', 'Mobility'])
        self.assertIsNone(detail['trainers'][0]['hourly_rate'])
        self.assertEqual(self.api.get('/api/v1/gyms/hidden/').status_code, 404)

    def test_unapproved_image_list_only_visible_to_owner(self):
        GymImage.objects.create(gym=self.hidden, external_url='https://example.test/hidden.png')
        self.api.force_authenticate(self.customer)
        self.assertEqual(self.api.get('/api/gyms/hidden/images/').status_code, 404)
        self.assertEqual(self.api.get('/api/gyms/gym/images/').status_code, 200)
        self.api.force_authenticate(self.owner)
        self.assertEqual(len(self.api.get('/api/gyms/hidden/images/').json()['results']), 1)

    def test_review_validation_conflict_and_visibility(self):
        url = '/api/v1/gyms/gym/reviews/'
        data = {'rating': 5, 'comment': 'A wonderful gym.'}
        self.assertEqual(self.api.post(url, data, format='json').status_code, 401)
        self.api.force_authenticate(self.customer)
        for invalid in [dict(data, rating=6), dict(data, rating=1.5), dict(data, rating=True), dict(data, comment='short')]:
            self.assertEqual(self.api.post(url, invalid, format='json').status_code, 400)
        created = self.api.post(url, data, format='json')
        self.assertEqual(created.status_code, 201)
        self.assertEqual(created.json()['review']['username'], self.customer.username)
        self.assertEqual(self.api.post(url, data, format='json').status_code, 409)
        self.assertEqual(self.api.get('/api/v1/gyms/gym/').json()['rating'], 5)
        self.assertEqual(self.api.post('/api/v1/gyms/hidden/reviews/', data, format='json').status_code, 404)
        Review.objects.filter(pk=created.json()['review']['id']).update(is_visible=False)
        detail = self.api.get('/api/v1/gyms/gym/').json()
        self.assertEqual((detail['reviews'], detail['review_count'], detail['rating']), ([], 0, 0))

    def test_trial_and_planless_requests_issue_only_session_on_approval(self):
        for offset, plan in enumerate([None, self.trial.pk]):
            self.api.force_authenticate(self.customer)
            future = (timezone.now() + timedelta(days=1, hours=offset)).isoformat()
            create = '/api/v1/gyms/gym/bookings/'
            data = {'booking_datetime': future}
            if plan is not None:
                data['plan'] = str(plan)  # React sends select values as strings.
            response = self.api.post(create, data, format='json')
            self.assertEqual(response.status_code, 201)
            booking = response.json()['booking']
            self.assertEqual(booking['status'], 'PENDING')
            self.assertEqual(booking['plan']['id'] if booking['plan'] else None, plan)
            self.assertEqual(self.api.post(create, data, format='json').status_code, 409)
            self.assertFalse(Session.objects.filter(booking_id=booking['id']).exists())
            self.api.force_authenticate(self.owner)
            url = f"/api/v1/operations/bookings/{booking['id']}/"
            self.assertEqual(self.api.post(url, {'action': 'confirm'}, format='json').status_code, 200)
            session = Session.objects.get(booking_id=booking['id'])
            self.assertTrue(session.qr_token)
            self.assertFalse(GymSubscription.objects.filter(source_booking_id=booking['id']).exists())
            self.api.force_authenticate(self.other)
            self.assertEqual(self.api.get('/api/v1/customer/bookings/').json()['results'], [])
            cancel = f"/api/v1/customer/bookings/{booking['id']}/cancel/"
            self.assertEqual(self.api.post(cancel).status_code, 404)
            self.api.force_authenticate(self.customer)
            visit = self.api.get('/api/v1/customer/visit/').json()
            qr = visit['upcoming_sessions'][0]
            self.assertEqual(qr['id'], session.id)
            self.assertTrue(qr['qr_data_uri'].startswith('data:image/png;base64,'))
            self.assertEqual(self.api.post(cancel).status_code, 200)
            self.assertEqual(self.api.get('/api/v1/customer/visit/').json()['upcoming_sessions'], [])
            session.refresh_from_db()
            self.assertEqual(session.status, Session.Status.CANCELLED)

    def test_invalid_booking_dates_and_plan_references(self):
        self.api.force_authenticate(self.customer)
        url = '/api/v1/gyms/gym/bookings/'
        future = (timezone.now() + timedelta(days=1)).isoformat()
        for data in [{'booking_datetime': 'bad'}, {'booking_datetime': '2099-02-30T12:00:00'},
                     {'booking_datetime': 42}, {'booking_datetime': timezone.now().isoformat()},
                     *[{'booking_datetime': future, 'plan': plan} for plan in [self.foreign.pk, 'bad', [], 0, True]]]:
            with self.subTest(data=data):
                self.assertEqual(self.api.post(url, data, format='json').status_code, 400)
        self.assertEqual(self.api.post('/api/v1/gyms/hidden/bookings/', {'booking_datetime': future}, format='json').status_code, 404)
        self.assertFalse(Booking.objects.exists())

    def test_schema_documents_scoped_operations(self):
        schema = SchemaGenerator().get_schema(public=True)
        paths = schema['paths']
        moderation = paths['/api/v1/operations/bookings/{booking_id}/']['post']
        self.assertIn('403', moderation['responses'])
        moderation_body = moderation['responses']['200']['content']['application/json']['schema']
        self.assertEqual(set(moderation_body['required']), {'ok', 'changed', 'booking'})
        detail = paths['/api/v1/gyms/{slug}/']['get']
        self.assertIn({}, detail['security'])
        fields = detail['responses']['200']['content']['application/json']['schema']['properties']
        hours = fields['popular_times']['properties']['hours']
        self.assertEqual((hours['minItems'], hours['maxItems']), (24, 24))
        self.assertTrue(fields['latitude']['nullable'])
        for suffix in ['bookings', 'reviews']:
            post = paths[f'/api/v1/gyms/{{slug}}/{suffix}/']['post']
            self.assertIn('requestBody', post)
            self.assertIn('201', post['responses'])
            self.assertIn('409', post['responses'])
            self.assertTrue(any(parameter['name'] == 'X-CSRFToken' for parameter in post['parameters']))
