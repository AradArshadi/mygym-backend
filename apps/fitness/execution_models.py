"""Persistence for completed workouts and canonical fitness activity."""

from datetime import timedelta

from django.conf import settings
from django.db import models
from django.db.models import Q


class CompletedSource(models.Model):
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    client_id = models.UUIDField()
    create_fingerprint = models.CharField(max_length=64)
    normalizer_version = models.PositiveSmallIntegerField(default=1)
    sport = models.ForeignKey('catalogue.Sport', on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        abstract = True
        constraints = [
            models.UniqueConstraint(fields=('owner', 'client_id'), name='%(class)s_owner_client_unique'),
        ]


class WorkoutExecution(CompletedSource):
    plan_version = models.ForeignKey('training.PlanVersion', on_delete=models.PROTECT, null=True)
    training_day = models.ForeignKey('training.TrainingDay', on_delete=models.PROTECT, null=True)
    scheduled_training = models.ForeignKey('fitness.ScheduledTraining', on_delete=models.RESTRICT, null=True)
    started_at = models.DateTimeField()
    ended_at = models.DateTimeField()
    elapsed_seconds = models.PositiveIntegerField()
    title = models.CharField(max_length=160)
    notes = models.TextField(blank=True, max_length=4000)

    class Meta(CompletedSource.Meta):
        indexes = [
            models.Index(fields=('owner', '-started_at', '-id'), name='execution_owner_start'),
            models.Index(fields=('owner', '-ended_at', '-id'), name='execution_owner_end'),
        ]
        constraints = [
            *CompletedSource.Meta.constraints,
            models.CheckConstraint(
                condition=Q(plan_version__isnull=True, training_day__isnull=True)
                | Q(plan_version__isnull=False, training_day__isnull=False),
                name='execution_plan_pair',
            ),
            models.CheckConstraint(
                condition=Q(
                    ended_at__gt=models.F('started_at'),
                    ended_at__lte=models.F('started_at') + timedelta(days=1),
                    elapsed_seconds__range=(1, 86400),
                ),
                name='execution_positive_duration',
            ),
        ]


class ManualActivity(CompletedSource):
    mode = models.CharField(max_length=32, null=True)


class ExerciseMovement(models.Model):
    execution = models.ForeignKey(WorkoutExecution, on_delete=models.CASCADE, related_name='movements')
    movement_id = models.UUIDField()
    exercise = models.ForeignKey('catalogue.Exercise', on_delete=models.PROTECT)
    exercise_revision = models.ForeignKey('catalogue.ExerciseRevision', on_delete=models.PROTECT)
    prescription = models.ForeignKey('training.ExercisePrescription', on_delete=models.PROTECT, null=True)
    replaces_prescription = models.ForeignKey(
        'training.ExercisePrescription', on_delete=models.PROTECT, null=True, related_name='+',
    )
    selected_catalog_revision = models.ForeignKey('catalogue.CatalogRevision', on_delete=models.PROTECT, null=True)
    position = models.PositiveSmallIntegerField()
    schema = models.CharField(max_length=32)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=('execution', 'movement_id'), name='movement_execution_uuid'),
            models.UniqueConstraint(fields=('execution', 'position'), name='movement_execution_position'),
            models.CheckConstraint(
                condition=Q(position__lte=999) & (
                    Q(prescription__isnull=False, replaces_prescription__isnull=True, selected_catalog_revision__isnull=True)
                    | Q(prescription__isnull=True, selected_catalog_revision__isnull=False)
                ),
                name='movement_attribution',
            ),
        ]
        indexes = [models.Index(fields=('exercise', 'schema', 'execution'), name='movement_previous_result')]


class ExerciseResult(models.Model):
    execution = models.ForeignKey(WorkoutExecution, on_delete=models.CASCADE, related_name='results')
    movement = models.ForeignKey(ExerciseMovement, on_delete=models.CASCADE, related_name='results')
    client_id = models.UUIDField()
    set_number = models.PositiveSmallIntegerField()
    schema = models.CharField(max_length=32)
    reps = models.PositiveSmallIntegerField(null=True)
    hold_seconds = models.PositiveIntegerField(null=True)
    load_kg = models.DecimalField(max_digits=7, decimal_places=3, null=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=('execution', 'client_id'), name='result_execution_uuid'),
            models.UniqueConstraint(fields=('movement', 'set_number'), name='result_movement_set'),
            models.CheckConstraint(condition=Q(set_number__range=(1, 1000)), name='result_set_range'),
            models.CheckConstraint(
                condition=(
                    (Q(schema='weighted_reps.v1', reps__isnull=False, reps__range=(1, 1000), hold_seconds__isnull=True)
                     & (Q(load_kg__isnull=True) | Q(load_kg__gte=0)))
                    | Q(schema='bodyweight_reps.v1', reps__isnull=False, reps__range=(1, 1000),
                        load_kg__isnull=True, hold_seconds__isnull=True)
                    | Q(schema='timed_hold.v1', hold_seconds__isnull=False, hold_seconds__range=(1, 86400),
                        load_kg__isnull=True, reps__isnull=True)
                ),
                name='result_schema_metrics',
            ),
        ]


class ActivityRecord(models.Model):
    class Source(models.TextChoices):
        EXECUTION = 'EXECUTION'
        MANUAL = 'MANUAL'
        LEGACY = 'LEGACY'

    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    source = models.CharField(max_length=12, choices=Source.choices)
    execution = models.OneToOneField(WorkoutExecution, on_delete=models.CASCADE, null=True)
    manual_activity = models.OneToOneField(ManualActivity, on_delete=models.CASCADE, null=True)
    sport = models.ForeignKey('catalogue.Sport', on_delete=models.PROTECT, null=True)
    start_at = models.DateTimeField()
    duration_seconds = models.PositiveBigIntegerField()
    title = models.CharField(max_length=160)
    notes = models.TextField(blank=True)
    inclusion = models.CharField(max_length=20)
    precision = models.CharField(max_length=20)
    timestamp_basis = models.CharField(max_length=24)
    state = models.CharField(max_length=12, default='RECORDED')
    voided_at = models.DateTimeField(null=True)
    revision = models.PositiveBigIntegerField(default=1)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(source='EXECUTION', execution__isnull=False, manual_activity__isnull=True, duration_seconds__gt=0)
                | Q(source='MANUAL', execution__isnull=True, manual_activity__isnull=False, duration_seconds__gt=0)
                | Q(source='LEGACY', execution__isnull=True, manual_activity__isnull=True),
                name='activity_source_identity',
            ),
            models.CheckConstraint(
                condition=Q(state='RECORDED', voided_at__isnull=True)
                | Q(state__in=('VOIDED', 'SUPERSEDED'), voided_at__isnull=False),
                name='activity_effective_state',
            ),
        ]
        indexes = [
            models.Index(fields=('owner', '-start_at', '-id'), name='activity_owner_start'),
            models.Index(fields=('owner', 'sport', '-start_at', '-id'), name='activity_owner_sport_start'),
            models.Index(fields=('owner', '-start_at'), condition=Q(state='RECORDED', inclusion='EXERCISE'),
                         name='activity_eligible_start'),
        ]


class MetricDefinition(models.Model):
    key = models.CharField(max_length=64)
    sport = models.ForeignKey('catalogue.Sport', on_delete=models.PROTECT)
    mode = models.CharField(max_length=32, null=True)
    schema_version = models.CharField(max_length=64)
    unit = models.CharField(max_length=32)
    value_kind = models.CharField(max_length=8)
    bounds = models.JSONField(default=dict)
    is_nullable = models.BooleanField(default=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=('schema_version', 'key'), name='metric_definition_schema_key'),
        ]


class ActivityMetric(models.Model):
    activity = models.ForeignKey(ActivityRecord, on_delete=models.CASCADE, related_name='metrics')
    definition = models.ForeignKey(MetricDefinition, on_delete=models.PROTECT)
    value_decimal = models.DecimalField(max_digits=16, decimal_places=3, null=True)
    value_integer = models.BigIntegerField(null=True)
    value_enum = models.CharField(max_length=32, null=True)
    is_unknown = models.BooleanField(default=False)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=('activity', 'definition'), name='activity_metric_definition'),
            models.CheckConstraint(
                condition=Q(is_unknown=True, value_decimal__isnull=True, value_integer__isnull=True, value_enum__isnull=True)
                | (
                    Q(is_unknown=False) & (
                        Q(value_decimal__isnull=False, value_integer__isnull=True, value_enum__isnull=True)
                        | Q(value_decimal__isnull=True, value_integer__isnull=False, value_enum__isnull=True)
                        | Q(value_decimal__isnull=True, value_integer__isnull=True, value_enum__isnull=False)
                    )
                ),
                name='activity_metric_known_value',
            ),
        ]


class LegacyActivityLink(models.Model):
    activity = models.OneToOneField(ActivityRecord, on_delete=models.CASCADE, related_name='legacy_link')
    workout_log = models.OneToOneField('fitness.WorkoutLog', on_delete=models.RESTRICT, related_name='activity_link')
    evidence_code = models.CharField(max_length=48)
    classified_at = models.DateTimeField(null=True)
    classified_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name='+')
