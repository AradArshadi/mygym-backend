from django.core.validators import RegexValidator
from django.db import models

slug_validator = RegexValidator(r'^[a-z0-9]+(?:[-_][a-z0-9]+)*\Z')


class Taxon(models.Model):
    slug = models.CharField(max_length=80, unique=True, validators=[slug_validator])
    canonical_name = models.CharField(max_length=160)
    archived_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        abstract = True


class Sport(Taxon):
    parent = models.ForeignKey('self', null=True, blank=True, on_delete=models.PROTECT)


class MuscleGroup(Taxon):
    parent = models.ForeignKey('self', null=True, blank=True, on_delete=models.PROTECT)
    region_slug = models.CharField(max_length=80, null=True, blank=True, validators=[slug_validator])


class AnatomyRegionMap(models.Model):
    class View(models.TextChoices):
        FRONT = 'front'
        BACK = 'back'

    muscle_group = models.ForeignKey(MuscleGroup, on_delete=models.PROTECT, related_name='anatomy_regions')
    view = models.CharField(max_length=5, choices=View.choices)
    key = models.CharField(max_length=80, validators=[slug_validator])

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['muscle_group', 'view', 'key'], name='catalogue_unique_anatomy_region'),
            models.CheckConstraint(condition=models.Q(view__in=['front', 'back']), name='catalogue_anatomy_view'),
        ]


class Equipment(Taxon):
    pass


class CatalogRevision(models.Model):
    created_at = models.DateTimeField(auto_now_add=True)
    reason = models.CharField(max_length=500)


class CurrentCatalog(models.Model):
    id = models.PositiveSmallIntegerField(primary_key=True, default=1, editable=False)
    revision = models.ForeignKey(CatalogRevision, on_delete=models.PROTECT)

    class Meta:
        constraints = [models.CheckConstraint(condition=models.Q(id=1), name='catalogue_singleton_pointer')]


class Modality(models.TextChoices):
    WEIGHTED_REPS = 'weighted_reps'
    BODYWEIGHT_REPS = 'bodyweight_reps'
    TIMED_HOLD = 'timed_hold'

    @property
    def schema(self):
        return f'{self.value}.v1'


MODALITY_SCHEMA = models.Q()
for modality in Modality:
    MODALITY_SCHEMA |= models.Q(modality=modality.value, schema=modality.schema)


class Exercise(Taxon):
    sport = models.ForeignKey(Sport, on_delete=models.PROTECT)
    modality = models.CharField(max_length=16, choices=Modality.choices)
    schema = models.CharField(max_length=19, editable=False)
    current_revision = models.OneToOneField(
        'ExerciseRevision', null=True, blank=True, on_delete=models.PROTECT, related_name='+',
    )

    class Meta:
        constraints = [models.CheckConstraint(condition=MODALITY_SCHEMA, name='catalogue_exercise_schema_matches')]


class ExerciseRevision(models.Model):
    exercise = models.ForeignKey(Exercise, on_delete=models.PROTECT, related_name='revisions')
    effective_from_revision = models.ForeignKey(CatalogRevision, on_delete=models.PROTECT, related_name='+')
    effective_to_revision = models.ForeignKey(CatalogRevision, null=True, blank=True, on_delete=models.PROTECT, related_name='+')
    name = models.CharField(max_length=160)
    instructions = models.TextField(max_length=2000, blank=True)
    modality = models.CharField(max_length=16, choices=Modality.choices)
    schema = models.CharField(max_length=19, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['exercise', 'effective_from_revision'], name='catalogue_exercise_revision_start'),
            models.UniqueConstraint(fields=['exercise'], condition=models.Q(effective_to_revision__isnull=True), name='catalogue_one_open_revision'),
            models.CheckConstraint(
                condition=models.Q(effective_to_revision__isnull=True) | models.Q(effective_to_revision__gt=models.F('effective_from_revision')),
                name='catalogue_revision_interval',
            ),
            models.CheckConstraint(condition=MODALITY_SCHEMA, name='catalogue_revision_schema_matches'),
        ]


class ExerciseMuscle(models.Model):
    exercise_revision = models.ForeignKey(ExerciseRevision, on_delete=models.PROTECT, related_name='muscles')
    muscle = models.ForeignKey(MuscleGroup, on_delete=models.PROTECT)
    primary = models.BooleanField(default=False)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['exercise_revision', 'muscle'], name='catalogue_unique_exercise_muscle')]


class ExerciseEquipment(models.Model):
    exercise_revision = models.ForeignKey(ExerciseRevision, on_delete=models.PROTECT, related_name='equipment')
    equipment = models.ForeignKey(Equipment, on_delete=models.PROTECT)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['exercise_revision', 'equipment'], name='catalogue_unique_exercise_equipment')]


class AssetIdentity(models.Model):
    revoked_at = models.DateTimeField(null=True, blank=True)


class ExerciseAsset(models.Model):
    class Kind(models.TextChoices):
        ILLUSTRATION = 'exercise_illustration'
        VIDEO = 'exercise_video'

    class Access(models.TextChoices):
        AUTHENTICATED = 'authenticated'
        PUBLIC = 'public'

    identity = models.ForeignKey(AssetIdentity, on_delete=models.PROTECT, related_name='revisions')
    revision = models.ForeignKey(CatalogRevision, on_delete=models.PROTECT)
    kind = models.CharField(max_length=21, choices=Kind.choices)
    bundle_key = models.CharField(max_length=160, null=True, blank=True)
    url = models.URLField(max_length=2048, null=True, blank=True)
    alt_text = models.CharField(max_length=160)
    credit = models.CharField(max_length=160, blank=True)
    license_code = models.CharField(max_length=80)
    access = models.CharField(max_length=13, choices=Access.choices)
    rights_verified_at = models.DateTimeField()
    exercises = models.ManyToManyField(ExerciseRevision, through='ExerciseAssetPlacement', related_name='assets')

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['identity', 'revision'], name='catalogue_unique_asset_revision'),
            models.CheckConstraint(
                condition=(models.Q(bundle_key__isnull=False, url__isnull=True) & ~models.Q(bundle_key=''))
                | models.Q(bundle_key__isnull=True, url__isnull=False, url__startswith='https://'),
                name='catalogue_asset_exact_locator',
            ),
        ]


class ExerciseAssetPlacement(models.Model):
    exercise_revision = models.ForeignKey(ExerciseRevision, on_delete=models.PROTECT, related_name='asset_placements')
    asset = models.ForeignKey(ExerciseAsset, on_delete=models.PROTECT)
    position = models.PositiveSmallIntegerField()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['exercise_revision', 'position'], name='catalogue_unique_asset_position'),
            models.UniqueConstraint(fields=['exercise_revision', 'asset'], name='catalogue_unique_asset_placement'),
            models.CheckConstraint(condition=models.Q(position__range=(0, 7)), name='catalogue_asset_position_range'),
        ]
