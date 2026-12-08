from django.conf import settings
from django.db import models

from apps.catalogue.models import Modality

MAX_REVISION = 2**53 - 1


class TrainingPlan(models.Model):
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    client_id = models.UUIDField()
    create_fingerprint = models.CharField(max_length=64, editable=False)
    normalizer_version = models.CharField(max_length=32, editable=False)
    sport = models.ForeignKey('catalogue.Sport', on_delete=models.PROTECT)
    initial_title = models.CharField(max_length=160)
    archived_at = models.DateTimeField(null=True)
    revision = models.PositiveBigIntegerField(default=1)
    latest_published_version = models.ForeignKey('PlanVersion', null=True, on_delete=models.PROTECT, related_name='+')
    current_draft_version = models.ForeignKey('PlanVersion', null=True, on_delete=models.PROTECT, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['owner', 'client_id'], name='training_unique_plan_client'),
            models.CheckConstraint(condition=models.Q(revision__range=(1, MAX_REVISION)), name='training_plan_revision_range'),
        ]
        indexes = [
            models.Index(fields=['owner', 'id'], name='training_plan_owner_id_idx'),
            models.Index(fields=['owner', 'archived_at'], name='training_plan_archive_idx'),
        ]


class PlanVersion(models.Model):
    class State(models.TextChoices):
        DRAFT = 'DRAFT'
        PUBLISHED = 'PUBLISHED'
        ABANDONED = 'ABANDONED'

    plan = models.ForeignKey(TrainingPlan, on_delete=models.CASCADE, related_name='versions')
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='+')
    client_id = models.UUIDField()
    create_fingerprint = models.CharField(max_length=64, editable=False)
    normalizer_version = models.CharField(max_length=32, editable=False)
    version_number = models.PositiveBigIntegerField()
    base_version = models.ForeignKey('self', null=True, on_delete=models.PROTECT, related_name='+')
    state = models.CharField(max_length=9, choices=State.choices, default=State.DRAFT)
    title = models.CharField(max_length=160)
    catalog_revision = models.ForeignKey('catalogue.CatalogRevision', null=True, on_delete=models.PROTECT)
    revision = models.PositiveBigIntegerField(default=1)
    published_at = models.DateTimeField(null=True)
    abandoned_at = models.DateTimeField(null=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['plan', 'version_number'], name='training_unique_version_number'),
            models.UniqueConstraint(fields=['owner', 'client_id'], name='training_unique_version_client'),
            models.UniqueConstraint(fields=['plan'], condition=models.Q(state='DRAFT'), name='training_one_draft_per_plan'),
            models.CheckConstraint(condition=models.Q(revision__range=(1, MAX_REVISION)), name='training_version_revision_range'),
            models.CheckConstraint(condition=models.Q(version_number__range=(1, MAX_REVISION)), name='training_version_number_range'),
            models.CheckConstraint(
                condition=models.Q(state='DRAFT', published_at__isnull=True, abandoned_at__isnull=True)
                | models.Q(state='PUBLISHED', published_at__isnull=False, abandoned_at__isnull=True, catalog_revision__isnull=False)
                | models.Q(state='ABANDONED', published_at__isnull=True, abandoned_at__isnull=False),
                name='training_version_state_timestamps',
            ),
        ]


class TrainingDay(models.Model):
    version = models.ForeignKey(PlanVersion, on_delete=models.CASCADE, related_name='days')
    client_id = models.UUIDField()
    day_number = models.PositiveSmallIntegerField()
    title = models.CharField(max_length=160)
    preferred_weekdays = models.JSONField(default=list)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['version', 'client_id'], name='training_unique_day_client'),
            models.UniqueConstraint(fields=['version', 'day_number'], name='training_unique_day_number'),
            models.CheckConstraint(condition=models.Q(day_number__range=(1, 31)), name='training_day_number_range'),
        ]
        ordering = ['day_number']


class ExercisePrescription(models.Model):
    version = models.ForeignKey(PlanVersion, on_delete=models.CASCADE, related_name='prescriptions')
    day = models.ForeignKey(TrainingDay, on_delete=models.CASCADE, related_name='prescriptions')
    client_id = models.UUIDField()
    exercise = models.ForeignKey('catalogue.Exercise', on_delete=models.PROTECT)
    exercise_revision = models.ForeignKey('catalogue.ExerciseRevision', on_delete=models.PROTECT)
    position = models.PositiveSmallIntegerField()
    schema = models.CharField(max_length=19, choices=[(modality.schema, modality.label) for modality in Modality])
    sets = models.PositiveSmallIntegerField()
    reps = models.PositiveSmallIntegerField(null=True)
    hold_seconds = models.PositiveIntegerField(null=True)
    load_kg = models.DecimalField(max_digits=7, decimal_places=3, null=True)
    rest_s = models.PositiveSmallIntegerField()

    class Meta:
        ordering = ['position']
        constraints = [
            models.UniqueConstraint(fields=['version', 'client_id'], name='training_unique_prescription_client'),
            models.UniqueConstraint(fields=['day', 'position'], name='training_unique_prescription_position'),
            models.CheckConstraint(
                condition=models.Q(position__range=(0, 49), sets__range=(1, 100), rest_s__range=(0, 600)),
                name='training_prescription_bounds',
            ),
            models.CheckConstraint(
                condition=models.Q(schema='weighted_reps.v1', reps__isnull=False, reps__range=(1, 1000), hold_seconds__isnull=True)
                & (models.Q(load_kg__isnull=True) | models.Q(load_kg__range=(0, 2000)))
                | models.Q(schema='bodyweight_reps.v1', reps__isnull=False, reps__range=(1, 1000),
                           hold_seconds__isnull=True, load_kg__isnull=True)
                | models.Q(schema='timed_hold.v1', hold_seconds__isnull=False, hold_seconds__range=(1, 86400),
                           reps__isnull=True, load_kg__isnull=True),
                name='training_prescription_schema_fields',
            ),
        ]
