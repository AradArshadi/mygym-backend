from django.db import IntegrityError, transaction
from django.test import TestCase
from django.utils import timezone

from apps.accounts.models import User
from apps.catalogue.models import Sport
from apps.fitness.models import ActivityMetric, ActivityRecord, MetricDefinition


class CompletedActivityConstraintsTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='activity-foundation')

    def activity(self, source):
        return ActivityRecord.objects.create(
            owner=self.user, source=source, start_at=timezone.now(), duration_seconds=0,
            title='Historic activity', inclusion='UNCLASSIFIED', precision='LEGACY_MINUTES',
            timestamp_basis='LEGACY_RECORDED_AT',
        )

    def test_legacy_record_can_have_zero_duration_but_execution_requires_a_source(self):
        self.assertEqual(self.activity(ActivityRecord.Source.LEGACY).duration_seconds, 0)
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.activity(ActivityRecord.Source.EXECUTION)

    def test_metrics_distinguish_zero_and_unknown_and_reject_both(self):
        activity = self.activity(ActivityRecord.Source.LEGACY)
        sport = Sport.objects.get(slug='strength')
        definitions = [
            MetricDefinition.objects.create(
                key=key, sport=sport, schema_version='test.v1',
                unit='count', value_kind='INTEGER',
            )
            for key in ('zero', 'unknown', 'invalid')
        ]
        zero = ActivityMetric.objects.create(activity=activity, definition=definitions[0], value_integer=0)
        unknown = ActivityMetric.objects.create(activity=activity, definition=definitions[1], is_unknown=True)
        self.assertEqual(zero.value_integer, 0)
        self.assertFalse(zero.is_unknown)
        self.assertIsNone(unknown.value_integer)
        self.assertTrue(unknown.is_unknown)
        with self.assertRaises(IntegrityError), transaction.atomic():
            ActivityMetric.objects.create(
                activity=activity, definition=definitions[2], is_unknown=True, value_integer=0,
            )
