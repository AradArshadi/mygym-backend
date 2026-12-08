from django.db import migrations


REVISION_GUARD = """
CREATE FUNCTION catalogue_guard_exercise_revision() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    published_revision bigint;
BEGIN
    SELECT revision_id INTO published_revision FROM catalogue_currentcatalog WHERE id = 1;

    IF TG_OP <> 'INSERT' AND OLD.effective_from_revision_id <= published_revision THEN
        IF TG_OP = 'DELETE' OR OLD.effective_to_revision_id IS NOT NULL
            OR NEW.effective_to_revision_id IS NULL OR NEW.effective_to_revision_id <= published_revision
            OR (to_jsonb(OLD) - 'effective_to_revision_id') <> (to_jsonb(NEW) - 'effective_to_revision_id') THEN
            RAISE integrity_constraint_violation USING MESSAGE = 'Published exercise revisions are immutable';
        END IF;
    END IF;
    IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;

    PERFORM id FROM catalogue_exercise WHERE id = NEW.exercise_id FOR UPDATE;
    IF EXISTS (
        SELECT 1 FROM catalogue_exerciserevision AS other
        WHERE other.exercise_id = NEW.exercise_id AND other.id <> NEW.id
        AND int8range(other.effective_from_revision_id, other.effective_to_revision_id)
            && int8range(NEW.effective_from_revision_id, NEW.effective_to_revision_id)
    ) THEN
        RAISE integrity_constraint_violation USING MESSAGE = 'Exercise revision intervals overlap';
    END IF;

    IF TG_OP = 'INSERT' AND NEW.effective_from_revision_id <= published_revision THEN
        RAISE integrity_constraint_violation USING MESSAGE = 'Cannot add a revision to a published catalogue';
    END IF;
    RETURN NEW;
END $$;

CREATE TRIGGER catalogue_revision_guard
BEFORE INSERT OR UPDATE OR DELETE ON catalogue_exerciserevision
FOR EACH ROW EXECUTE FUNCTION catalogue_guard_exercise_revision();
"""

RELATION_GUARD = """
CREATE FUNCTION catalogue_guard_exercise_relationship() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    published_revision bigint;
BEGIN
    SELECT revision_id INTO published_revision FROM catalogue_currentcatalog WHERE id = 1;
    IF TG_OP <> 'INSERT' AND EXISTS (
        SELECT 1 FROM catalogue_exerciserevision
        WHERE id = OLD.exercise_revision_id AND effective_from_revision_id <= published_revision
    ) THEN
        RAISE integrity_constraint_violation USING MESSAGE = 'Published exercise relationships are immutable';
    END IF;
    IF TG_OP <> 'DELETE' AND EXISTS (
        SELECT 1 FROM catalogue_exerciserevision
        WHERE id = NEW.exercise_revision_id AND effective_from_revision_id <= published_revision
    ) THEN
        RAISE integrity_constraint_violation USING MESSAGE = 'Published exercise relationships are immutable';
    END IF;
    IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
    RETURN NEW;
END $$;
"""

IDENTITY_GUARD = """
CREATE FUNCTION catalogue_guard_exercise_identity() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF (NEW.slug, NEW.sport_id, NEW.modality, NEW.schema) <>
       (OLD.slug, OLD.sport_id, OLD.modality, OLD.schema) THEN
        RAISE integrity_constraint_violation USING MESSAGE = 'Exercise identity is immutable';
    END IF;
    IF NEW.current_revision_id IS DISTINCT FROM OLD.current_revision_id AND (
        NEW.current_revision_id IS NULL OR NOT EXISTS (
            SELECT 1 FROM catalogue_exerciserevision
            WHERE id = NEW.current_revision_id AND exercise_id = NEW.id AND effective_to_revision_id IS NULL
            AND modality = NEW.modality AND schema = NEW.schema
        )
    ) THEN
        RAISE integrity_constraint_violation USING MESSAGE = 'Invalid current exercise revision';
    END IF;
    RETURN NEW;
END $$;

CREATE TRIGGER catalogue_identity_guard
BEFORE UPDATE ON catalogue_exercise
FOR EACH ROW EXECUTE FUNCTION catalogue_guard_exercise_identity();
"""

ASSET_GUARD = """
CREATE FUNCTION catalogue_guard_asset_revision() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    published_revision bigint;
BEGIN
    SELECT revision_id INTO published_revision FROM catalogue_currentcatalog WHERE id = 1;
    IF TG_OP <> 'INSERT' AND OLD.revision_id <= published_revision THEN
        RAISE integrity_constraint_violation USING MESSAGE = 'Published asset metadata is immutable';
    END IF;
    IF TG_OP <> 'DELETE' AND NEW.revision_id <= published_revision THEN
        RAISE integrity_constraint_violation USING MESSAGE = 'Cannot add an asset to a published catalogue';
    END IF;
    IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
    RETURN NEW;
END $$;

CREATE TRIGGER catalogue_asset_guard
BEFORE INSERT OR UPDATE OR DELETE ON catalogue_exerciseasset
FOR EACH ROW EXECUTE FUNCTION catalogue_guard_asset_revision();
"""

RELATIONS = ('exercisemuscle', 'exerciseequipment', 'exerciseassetplacement')


def install(apps, schema_editor):
    if schema_editor.connection.vendor != 'postgresql':
        return
    for sql in (REVISION_GUARD, RELATION_GUARD, IDENTITY_GUARD, ASSET_GUARD):
        schema_editor.execute(sql)
    for table in RELATIONS:
        schema_editor.execute(
            f'CREATE TRIGGER catalogue_relationship_guard BEFORE INSERT OR UPDATE OR DELETE ON catalogue_{table} '
            'FOR EACH ROW EXECUTE FUNCTION catalogue_guard_exercise_relationship()'
        )


def remove(apps, schema_editor):
    if schema_editor.connection.vendor != 'postgresql':
        return
    for table, trigger in (
        ('exerciserevision', 'revision_guard'), ('exercise', 'identity_guard'), ('exerciseasset', 'asset_guard'),
        *((table, 'relationship_guard') for table in RELATIONS),
    ):
        schema_editor.execute(f'DROP TRIGGER catalogue_{trigger} ON catalogue_{table}')
    for function in ('exercise_revision', 'exercise_relationship', 'exercise_identity', 'asset_revision'):
        schema_editor.execute(f'DROP FUNCTION catalogue_guard_{function}()')


class Migration(migrations.Migration):
    dependencies = [('catalogue', '0002_initialize_catalogue')]
    operations = [migrations.RunPython(install, remove)]
