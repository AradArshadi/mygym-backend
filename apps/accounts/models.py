from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.contrib.auth.models import AbstractUser
from django.core.exceptions import ValidationError
from django.db import models, router, transaction


class User(AbstractUser):
    class Role(models.TextChoices):
        CUSTOMER = 'CUSTOMER', 'Customer'
        OWNER = 'OWNER', 'Gym Owner'
        TRAINER = 'TRAINER', 'Trainer'
        ADMIN = 'ADMIN', 'Admin'

    role = models.CharField(max_length=20, choices=Role.choices, default=Role.CUSTOMER)
    phone = models.CharField(max_length=30, blank=True)

    def save(self, *args, **kwargs):
        if not self._state.adding:
            return super().save(*args, **kwargs)
        database = kwargs.get('using') or router.db_for_write(type(self), instance=self)
        with transaction.atomic(using=database):
            super().save(*args, **kwargs)
            AthletePreference.objects.using(database).get_or_create(user=self)

    @property
    def is_owner(self):
        return self.role == self.Role.OWNER

    @property
    def is_trainer(self):
        return self.role == self.Role.TRAINER


def validate_reporting_timezone(zone):
    try:
        ZoneInfo(zone)
    except (ValueError, ZoneInfoNotFoundError) as error:
        raise ValidationError('Use a valid IANA timezone.', code='invalid_timezone') from error


class AthletePreference(models.Model):
    user = models.OneToOneField(User, primary_key=True, on_delete=models.CASCADE, related_name='athlete_preference')
    reporting_timezone = models.CharField(max_length=64, default='Europe/Berlin', validators=[validate_reporting_timezone])
    data_generation = models.UUIDField(default=uuid4, unique=True, editable=False)
    revision = models.PositiveBigIntegerField(default=1)
    write_blocked = models.BooleanField(default=False)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=models.Q(revision__range=(1, 2**53 - 1)), name='athlete_preference_revision_range'),
        ]


class IdempotencyRecord(models.Model):
    actor = models.ForeignKey(User, on_delete=models.CASCADE)
    key = models.UUIDField()
    generation = models.UUIDField()
    normalizer_version = models.CharField(max_length=32)
    fingerprint = models.CharField(max_length=64)
    method = models.CharField(max_length=6)
    route = models.CharField(max_length=256)
    conditional_tag = models.CharField(max_length=128, null=True)
    response_status = models.PositiveSmallIntegerField()
    response_body = models.BinaryField()
    stable_headers = models.JSONField(default=dict)
    committed_at = models.DateTimeField()
    expires_at = models.DateTimeField(db_index=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['actor', 'key'], name='account_unique_idempotency_key'),
            models.CheckConstraint(
                condition=models.Q(response_status__in=[200, 201], expires_at__gt=models.F('committed_at')),
                name='account_valid_idempotency_receipt',
            ),
        ]
