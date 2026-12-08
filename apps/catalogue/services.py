from contextlib import contextmanager
from unicodedata import category
from urllib.parse import urlsplit

from django.core.exceptions import ValidationError
from django.db import connection, transaction
from django.utils import timezone

from .models import (
    AnatomyRegionMap, AssetIdentity, CatalogRevision, CurrentCatalog, Equipment, Exercise,
    ExerciseAsset, ExerciseAssetPlacement, ExerciseEquipment, ExerciseMuscle, ExerciseRevision,
    Modality, MuscleGroup, Sport,
)


def _text(value, maximum, *, blank=False):
    if len(value) > maximum or (not blank and not value.strip()) or any(category(char) == 'Cc' for char in value):
        raise ValidationError('Invalid catalogue text.')
    return value


@contextmanager
def catalog_snapshot():
    """Hold the current pointer while reading its rows and prefetched relations."""
    with transaction.atomic():
        if connection.vendor == 'postgresql':
            table = connection.ops.quote_name(CurrentCatalog._meta.db_table)
            with connection.cursor() as cursor:
                cursor.execute(f'SELECT id FROM {table} WHERE id = %s FOR SHARE', [1])
        yield CurrentCatalog.objects.select_related('revision').get(pk=1).revision


@contextmanager
def edit_catalog(reason):
    """The sole runtime boundary for curated writes. Publish the pointer last."""
    _text(reason, 500)
    with transaction.atomic():
        pointer = CurrentCatalog.objects.select_for_update().get(pk=1)
        revision = CatalogRevision.objects.create(reason=reason.strip())
        editor = CatalogEditor(revision)
        try:
            yield editor
            previous_revision = pointer.revision_id
            pointer.refresh_from_db(fields=['revision'])
            if pointer.revision_id != previous_revision:
                raise ValidationError('Nested catalogue publication cannot replace the current revision.')
            pointer.revision = revision
            pointer.save(update_fields=['revision'])
        finally:
            editor.revision = None


class CatalogEditor:
    def __init__(self, revision):
        self.revision = revision

    def _require_edit(self):
        if self.revision is None:
            raise RuntimeError('Catalogue editor has closed.')

    def taxon(self, model, slug, name, *, parent=None, region_slug=None, regions=(), archived=False):
        self._require_edit()
        if model not in (Sport, MuscleGroup, Equipment):
            raise ValidationError('Unsupported taxonomy.')
        item = model.objects.filter(slug=slug).first() or model(slug=slug)
        item.canonical_name = _text(name, 160).strip()
        item.archived_at = (item.archived_at or timezone.now()) if archived else None
        if model in (Sport, MuscleGroup):
            if parent is not None and (type(parent) is not model or parent.pk is None):
                raise ValidationError('Invalid taxonomy parent.')
            ancestor_id = parent.pk if parent else None
            ancestors = {item.pk}
            while ancestor_id is not None:
                if ancestor_id in ancestors:
                    raise ValidationError('Taxonomy parents must be acyclic.')
                ancestors.add(ancestor_id)
                ancestor_id = model.objects.values_list('parent_id', flat=True).get(pk=ancestor_id)
            item.parent = parent
        if model is MuscleGroup:
            if len(regions) > 20 or len(set(regions)) != len(regions):
                raise ValidationError('Invalid anatomy mappings.')
            item.region_slug = region_slug
        item.full_clean()
        item.save()
        if model is MuscleGroup:
            mappings = [AnatomyRegionMap(muscle_group=item, view=view, key=key) for view, key in regions]
            for mapping in mappings:
                mapping.full_clean(validate_unique=False, validate_constraints=False)
            item.anatomy_regions.all().delete()
            AnatomyRegionMap.objects.bulk_create(mappings)
        return item

    def exercise(self, *, slug, sport, modality, name, instructions='', muscles=(), equipment=(), assets=()):
        self._require_edit()
        modality = Modality(modality)
        name = _text(name, 160).strip()
        _text(instructions, 2000, blank=True)
        for identifiers, maximum in (
            ([muscle.pk for muscle, _ in muscles], 32),
            ([item.pk for item in equipment], 20),
            ([asset.pk for asset in assets], 4),
        ):
            if len(identifiers) > maximum or None in identifiers or len(set(identifiers)) != len(identifiers):
                raise ValidationError('Invalid exercise relationships.')
        if (
            not Sport.objects.filter(pk=sport.pk, archived_at__isnull=True).exists()
            or MuscleGroup.objects.filter(pk__in=[muscle.pk for muscle, _ in muscles], archived_at__isnull=True).count() != len(muscles)
            or Equipment.objects.filter(pk__in=[item.pk for item in equipment], archived_at__isnull=True).count() != len(equipment)
        ):
            raise ValidationError('Use active taxonomy for a new revision.')
        if ExerciseAsset.objects.filter(
            pk__in=[asset.pk for asset in assets], identity__revoked_at__isnull=True,
        ).count() != len(assets):
            raise ValidationError('Use only assets with current rights.')
        exercise = Exercise.objects.filter(slug=slug).select_related('current_revision').first()
        if exercise is None:
            exercise = Exercise(slug=slug, canonical_name=name, sport=sport, modality=modality, schema=modality.schema)
            exercise.full_clean()
            exercise.save()
        elif (exercise.sport_id, exercise.modality) != (sport.pk, modality):
            raise ValidationError('Sport and modality are immutable for an exercise identity.')

        current = exercise.current_revision
        if current:
            if current.effective_from_revision_id >= self.revision.pk:
                raise ValidationError('Publish an exercise at most once per catalogue revision.')
            current.effective_to_revision = self.revision
            current.save(update_fields=['effective_to_revision'])
        snapshot = ExerciseRevision.objects.create(
            exercise=exercise, effective_from_revision=self.revision, name=name,
            instructions=instructions, modality=modality, schema=modality.schema,
        )
        ExerciseMuscle.objects.bulk_create([
            ExerciseMuscle(exercise_revision=snapshot, muscle=muscle, primary=primary) for muscle, primary in muscles
        ])
        ExerciseEquipment.objects.bulk_create([
            ExerciseEquipment(exercise_revision=snapshot, equipment=item) for item in equipment
        ])
        ExerciseAssetPlacement.objects.bulk_create([
            ExerciseAssetPlacement(exercise_revision=snapshot, asset=asset, position=position)
            for position, asset in enumerate(assets)
        ])
        exercise.current_revision = snapshot
        exercise.canonical_name = name
        exercise.save(update_fields=['current_revision', 'canonical_name'])
        return exercise

    def archive_exercise(self, exercise_id):
        self._require_edit()
        Exercise.objects.filter(pk=exercise_id, archived_at__isnull=True).update(archived_at=timezone.now())

    def asset(self, *, identity=None, **metadata):
        """Call only for curator-approved rights and approved locator."""
        self._require_edit()
        if identity is not None and not AssetIdentity.objects.filter(pk=identity.pk, revoked_at__isnull=True).exists():
            raise ValidationError('Revoked asset identities cannot be reused.')
        license_code = _text(metadata['license_code'], 80)
        if license_code.strip().upper() == 'MOCK_ONLY_NOT_LICENSED':
            raise ValidationError('Synthetic asset licenses cannot be published.')
        _text(metadata['alt_text'], 160)
        _text(metadata.get('credit', ''), 160, blank=True)
        if metadata.get('bundle_key') is not None:
            _text(metadata['bundle_key'], 160)
        elif metadata.get('url') is not None:
            url = urlsplit(metadata['url'])
            if not metadata['url'].startswith('https://') or not url.hostname or url.username or url.password:
                raise ValidationError('Use an approved HTTPS locator without credentials.')
        asset = ExerciseAsset(
            identity=identity or AssetIdentity.objects.create(),
            revision=self.revision, rights_verified_at=timezone.now(), **metadata,
        )
        asset.full_clean()
        asset.save()
        return asset

    def revoke_asset(self, asset_id):
        self._require_edit()
        AssetIdentity.objects.filter(pk=asset_id, revoked_at__isnull=True).update(revoked_at=timezone.now())
