from django.conf import settings
from django.db import models
from django.db.models import Q


class ScheduledTraining(models.Model):
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    client_id = models.UUIDField()
    create_fingerprint = models.CharField(max_length=64)
    normalizer_version = models.PositiveSmallIntegerField(default=1)
    plan_version = models.ForeignKey('training.PlanVersion', on_delete=models.RESTRICT)
    training_day = models.ForeignKey('training.TrainingDay', on_delete=models.RESTRICT)
    planned_date = models.DateField()
    timezone = models.CharField(max_length=64)
    local_time = models.TimeField(null=True)
    planned_for = models.DateTimeField(null=True)
    status = models.CharField(max_length=9, default='PLANNED')
    effective_execution = models.OneToOneField('fitness.WorkoutExecution', null=True, on_delete=models.RESTRICT)
    revision = models.PositiveBigIntegerField(default=1)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=('owner', 'client_id'), name='schedule_owner_client_unique'),
            models.UniqueConstraint(fields=('owner', 'plan_version', 'training_day', 'planned_date'),
                                    condition=Q(status__in=('PLANNED', 'COMPLETED')), name='schedule_live_occurrence_unique'),
            models.CheckConstraint(condition=Q(local_time__isnull=True, planned_for__isnull=True)
                                   | Q(local_time__isnull=False, planned_for__isnull=False,
                                       local_time__regex=r'^[0-9]{2}:[0-9]{2}:00([.]0+)?$',
                                       planned_for__second=0), name='schedule_time_pair'),
            models.CheckConstraint(condition=Q(status='COMPLETED', effective_execution__isnull=False)
                                   | Q(status__in=('PLANNED', 'SKIPPED'), effective_execution__isnull=True),
                                   name='schedule_effective_state'),
            models.CheckConstraint(condition=Q(revision__range=(1, 9007199254740991)), name='schedule_revision_range'),
        ]
        indexes = [
            models.Index(fields=('owner', 'planned_date', 'id'), name='schedule_owner_date_idx'),
            models.Index(fields=('owner', 'planned_for', 'id'), name='schedule_owner_instant_idx'),
        ]
