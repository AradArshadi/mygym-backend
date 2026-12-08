from django.db import migrations


GUARDS = """
CREATE FUNCTION training_guard_plan() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'UPDATE' AND (NEW.owner_id, NEW.client_id, NEW.sport_id, NEW.initial_title,
        NEW.create_fingerprint, NEW.normalizer_version) IS DISTINCT FROM
        (OLD.owner_id, OLD.client_id, OLD.sport_id, OLD.initial_title, OLD.create_fingerprint, OLD.normalizer_version) THEN
        RAISE integrity_constraint_violation USING MESSAGE = 'Training plan identity is immutable';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM catalogue_sport WHERE id = NEW.sport_id AND slug = 'strength') THEN
        RAISE integrity_constraint_violation USING MESSAGE = 'Training plans require the strength sport';
    END IF;
    IF NEW.latest_published_version_id IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM training_planversion
        WHERE id = NEW.latest_published_version_id AND plan_id = NEW.id AND state = 'PUBLISHED'
    ) THEN
        RAISE integrity_constraint_violation USING MESSAGE = 'Invalid published plan pointer';
    END IF;
    IF NEW.current_draft_version_id IS NOT NULL AND (
        NEW.archived_at IS NOT NULL OR NOT EXISTS (
            SELECT 1 FROM training_planversion
            WHERE id = NEW.current_draft_version_id AND plan_id = NEW.id AND state = 'DRAFT'
        )
    ) THEN
        RAISE integrity_constraint_violation USING MESSAGE = 'Invalid draft plan pointer';
    END IF;
    RETURN NEW;
END $$;

CREATE FUNCTION training_guard_version() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP <> 'INSERT' AND OLD.state <> 'DRAFT' THEN
        RAISE integrity_constraint_violation USING MESSAGE = 'Finalized plan versions are immutable';
    END IF;
    IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
    IF TG_OP = 'INSERT' AND NEW.state <> 'DRAFT' THEN
        RAISE integrity_constraint_violation USING MESSAGE = 'A plan version starts as a draft';
    END IF;
    IF TG_OP = 'UPDATE' AND (NEW.plan_id, NEW.owner_id, NEW.client_id, NEW.version_number, NEW.base_version_id,
        NEW.create_fingerprint, NEW.normalizer_version) IS DISTINCT FROM
        (OLD.plan_id, OLD.owner_id, OLD.client_id, OLD.version_number, OLD.base_version_id,
         OLD.create_fingerprint, OLD.normalizer_version) THEN
        RAISE integrity_constraint_violation USING MESSAGE = 'Plan version identity is immutable';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM training_trainingplan WHERE id = NEW.plan_id AND owner_id = NEW.owner_id)
        OR (NEW.base_version_id IS NOT NULL AND NOT EXISTS (
            SELECT 1 FROM training_planversion
            WHERE id = NEW.base_version_id AND plan_id = NEW.plan_id AND state = 'PUBLISHED'
        )) THEN
        RAISE integrity_constraint_violation USING MESSAGE = 'Invalid plan version ownership or base';
    END IF;
    IF NEW.state <> 'DRAFT' AND (NEW.title, NEW.catalog_revision_id) IS DISTINCT FROM (OLD.title, OLD.catalog_revision_id) THEN
        RAISE integrity_constraint_violation USING MESSAGE = 'Finalize the reviewed draft without changing its content';
    END IF;
    IF NEW.state = 'PUBLISHED' AND (
        NOT EXISTS (SELECT 1 FROM training_trainingday WHERE version_id = NEW.id) OR EXISTS (
            SELECT 1 FROM training_trainingday WHERE version_id = NEW.id
            GROUP BY version_id HAVING min(day_number) <> 1 OR max(day_number) <> count(*)
        ) OR EXISTS (
            SELECT 1 FROM training_trainingday AS day
            LEFT JOIN training_exerciseprescription AS item ON item.day_id = day.id
            WHERE day.version_id = NEW.id GROUP BY day.id
            HAVING count(item.id) = 0 OR min(item.position) <> 0 OR max(item.position) <> count(item.id) - 1
        ) OR (SELECT count(*) FROM training_exerciseprescription WHERE version_id = NEW.id) > 500
    ) THEN
        RAISE integrity_constraint_violation USING MESSAGE = 'Published versions require complete training days';
    END IF;
    RETURN NEW;
END $$;

CREATE FUNCTION training_require_draft(parent_id bigint) RETURNS void LANGUAGE plpgsql AS $$
DECLARE
    parent_state varchar;
BEGIN
    SELECT state INTO parent_state FROM training_planversion WHERE id = parent_id FOR UPDATE;
    IF parent_state IS DISTINCT FROM 'DRAFT' THEN
        RAISE integrity_constraint_violation USING MESSAGE = 'Finalized plan content is immutable';
    END IF;
END $$;

CREATE FUNCTION training_guard_child() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP <> 'INSERT' THEN PERFORM training_require_draft(OLD.version_id); END IF;
    IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
    IF TG_OP = 'UPDATE' AND (OLD.version_id, OLD.client_id) IS DISTINCT FROM (NEW.version_id, NEW.client_id) THEN
        RAISE integrity_constraint_violation USING MESSAGE = 'Training child identity is immutable';
    END IF;
    IF TG_OP = 'INSERT' THEN
        PERFORM training_require_draft(NEW.version_id);
    END IF;
    IF TG_TABLE_NAME = 'training_trainingday' THEN
        IF jsonb_typeof(NEW.preferred_weekdays) <> 'array' THEN
            RAISE integrity_constraint_violation USING MESSAGE = 'Expected a weekday array';
        END IF;
        IF EXISTS (SELECT 1 FROM jsonb_array_elements(NEW.preferred_weekdays) AS weekday(value)
                   WHERE value::text !~ '^[1-7]$')
            OR NEW.preferred_weekdays <> (
                SELECT coalesce(jsonb_agg(DISTINCT value ORDER BY value), '[]'::jsonb)
                FROM jsonb_array_elements(NEW.preferred_weekdays) AS weekday(value)
            ) THEN
            RAISE integrity_constraint_violation USING MESSAGE = 'Weekdays must be unique sorted ISO integers';
        END IF;
    END IF;
    RETURN NEW;
END $$;

CREATE FUNCTION training_guard_prescription() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'UPDATE' AND (OLD.day_id, OLD.exercise_id) IS DISTINCT FROM (NEW.day_id, NEW.exercise_id) THEN
        RAISE integrity_constraint_violation USING MESSAGE = 'Prescription identity is immutable';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM training_trainingday WHERE id = NEW.day_id AND version_id = NEW.version_id)
        OR NOT EXISTS (
            SELECT 1 FROM catalogue_exerciserevision
            WHERE id = NEW.exercise_revision_id AND exercise_id = NEW.exercise_id AND schema = NEW.schema
        ) THEN
        RAISE integrity_constraint_violation USING MESSAGE = 'Invalid prescription day or exercise revision';
    END IF;
    RETURN NEW;
END $$;

CREATE TRIGGER training_plan_guard BEFORE INSERT OR UPDATE ON training_trainingplan
FOR EACH ROW EXECUTE FUNCTION training_guard_plan();
CREATE TRIGGER training_version_guard BEFORE INSERT OR UPDATE OR DELETE ON training_planversion
FOR EACH ROW EXECUTE FUNCTION training_guard_version();
CREATE TRIGGER training_day_guard BEFORE INSERT OR UPDATE OR DELETE ON training_trainingday
FOR EACH ROW EXECUTE FUNCTION training_guard_child();
CREATE TRIGGER training_item_draft_guard BEFORE INSERT OR UPDATE OR DELETE ON training_exerciseprescription
FOR EACH ROW EXECUTE FUNCTION training_guard_child();
CREATE TRIGGER training_item_reference_guard BEFORE INSERT OR UPDATE ON training_exerciseprescription
FOR EACH ROW EXECUTE FUNCTION training_guard_prescription();
"""

REMOVE = """
DROP TRIGGER training_item_reference_guard ON training_exerciseprescription;
DROP TRIGGER training_item_draft_guard ON training_exerciseprescription;
DROP TRIGGER training_day_guard ON training_trainingday;
DROP TRIGGER training_version_guard ON training_planversion;
DROP TRIGGER training_plan_guard ON training_trainingplan;
DROP FUNCTION training_guard_prescription();
DROP FUNCTION training_guard_child();
DROP FUNCTION training_require_draft(bigint);
DROP FUNCTION training_guard_version();
DROP FUNCTION training_guard_plan();
"""


def install(apps, schema_editor):
    if schema_editor.connection.vendor == 'postgresql':
        schema_editor.execute(GUARDS)


def remove(apps, schema_editor):
    if schema_editor.connection.vendor == 'postgresql':
        schema_editor.execute(REMOVE)


class Migration(migrations.Migration):
    dependencies = [('training', '0001_initial')]
    operations = [migrations.RunPython(install, remove)]
