from django.conf import settings
from django.db.models import Q

from apps.api.v2 import invalid, utc_timestamp, wire_id
from apps.catalogue.models import CatalogRevision, ExerciseRevision, Sport
from apps.training.models import ExercisePrescription, PlanVersion, TrainingDay
from apps.training.transport import client_uuid, conflict

from . import activity_services as activity
from .models import ExerciseMovement, ExerciseResult, WorkoutExecution
from .scheduling import find_schedule, update_schedule


ATTRIBUTION = ('exercise_id', 'exercise_position', 'prescription_id', 'replaces_prescription_id', 'catalog_revision', 'schema')


def normalize_workout(body):
    results = []
    groups, positions, seen_ids, set_slots = {}, {}, set(), set()
    for row in body['results']:
        item = {**row, **{key: row.get(key) for key in ATTRIBUTION}}
        item['client_id'] = client_uuid(row['client_id'])
        movement = item['movement_id'] = client_uuid(row['movement_id'])
        position = item['exercise_position']
        slot = (movement, item['set_number'])
        attribution = tuple(item[key] for key in ATTRIBUTION)
        if (item['client_id'] in seen_ids or slot in set_slots
                or groups.setdefault(movement, attribution) != attribution
                or positions.setdefault(position, movement) != movement):
            raise invalid('Result IDs, movement positions, attribution and set numbers must be consistent.')
        seen_ids.add(item['client_id'])
        set_slots.add(slot)
        if item['schema'] == 'weighted_reps.v1':
            item['metrics'] = {**row['metrics'], 'load_kg': activity.decimal_value(row['metrics']['load_kg'], 2000)}
        results.append(item)
    if len(groups) > 100:
        raise invalid('A workout may contain at most 100 movements.')
    return {
        **body, 'client_id': client_uuid(body['client_id']), 'notes': body.get('notes') or '',
        **{key: body.get(key) for key in ('plan_version_id', 'training_day_id', 'scheduled_training_id')},
        'started_at': utc_timestamp(activity.parse_timestamp(body['started_at'])),
        'ended_at': utc_timestamp(activity.parse_timestamp(body['ended_at'])),
        'results': sorted(results, key=lambda row: (row['exercise_position'], row['set_number'])),
    }


def plan_day(owner, body):
    version_id, day_id = body['plan_version_id'], body['training_day_id']
    if (version_id is None) != (day_id is None):
        raise conflict('reference_mismatch', 'Select both a published version and its training day.')
    if version_id is None:
        return None, None
    version = activity.locate(PlanVersion.objects.all(), owner_id=owner, pk=version_id)
    day = activity.locate(TrainingDay.objects.all(), version__owner_id=owner, pk=day_id)
    if version.state != PlanVersion.State.PUBLISHED:
        raise conflict('invalid_state', 'Only a published version can be completed.')
    if day.version_id != version.pk:
        raise conflict('reference_mismatch', 'The day does not belong to this version.')
    return version, day


def movement_for(execution, row):
    prescription_id, replaced_id, catalogue = (row[key] for key in ATTRIBUTION[2:5])
    fields = {'execution': execution, 'movement_id': row['movement_id'], 'position': row['exercise_position'],
              'schema': row['schema']}
    if prescription_id or replaced_id:
        if not execution.training_day_id or (prescription_id and replaced_id):
            raise conflict('reference_mismatch', 'Invalid prescription attribution.')
        prescription = activity.locate(
            ExercisePrescription.objects.select_related('exercise_revision'),
            version__owner_id=execution.owner_id, pk=prescription_id or replaced_id,
        )
        if prescription.day_id != execution.training_day_id:
            raise conflict('reference_mismatch', 'Prescription belongs to a different training day.')
        if prescription_id:
            if catalogue is not None or str(prescription.exercise_id) != row['exercise_id']:
                raise conflict('reference_mismatch', 'The actual exercise does not match the prescription.')
            fields['prescription'] = prescription
            revision = prescription.exercise_revision
        else:
            if str(prescription.exercise_id) == row['exercise_id']:
                raise conflict('reference_mismatch', 'A substitute must use a different exercise.')
            fields['replaces_prescription'] = prescription
    if not prescription_id:
        if catalogue is None or not CatalogRevision.objects.filter(pk=catalogue).exists():
            raise conflict('catalog_reference_unavailable', 'A retained catalogue revision is required.')
        revision = ExerciseRevision.objects.filter(
            exercise_id=row['exercise_id'], effective_from_revision_id__lte=catalogue,
        ).filter(Q(effective_to_revision__isnull=True) | Q(effective_to_revision_id__gt=catalogue)).first()
        if revision is None:
            raise conflict('catalog_reference_unavailable', 'The exercise is unavailable at the selected revision.')
        fields['selected_catalog_revision_id'] = catalogue
    if revision.schema != row['schema']:
        raise conflict('reference_mismatch', 'The actual metrics do not match the exercise revision.')
    return ExerciseMovement.objects.create(**fields, exercise_id=revision.exercise_id, exercise_revision=revision)


def workout_write(owner, target, tag, body):
    digest = activity.create_digest('workout_execution', body)
    execution = WorkoutExecution.objects.filter(owner_id=owner, client_id=body['client_id']).first()
    status = 200
    if execution:
        activity.verify_duplicate(execution, digest)
    else:
        status = 201
        start, end = (activity.parse_timestamp(body[key]) for key in ('started_at', 'ended_at'))
        seconds = (end - start).total_seconds()
        if not 1 <= seconds <= 86400 or any(row['metrics'].get('hold_seconds', 0) > int(seconds) for row in body['results']):
            raise invalid('Invalid workout duration or hold duration.')
        activity.ensure_not_future(end, 0)
        schedule = None
        if body['scheduled_training_id'] is None:
            version, day = plan_day(owner, body)
        else:
            if not settings.T4_SCHEDULING_ENABLED:
                raise conflict('invalid_state', 'Scheduled training is not available.')
            schedule = find_schedule(owner, body['scheduled_training_id'])
            if (schedule.status != 'PLANNED' or str(schedule.plan_version_id) != body['plan_version_id']
                    or str(schedule.training_day_id) != body['training_day_id']):
                raise conflict('schedule_conflict', 'This occurrence cannot accept the submitted completion.')
            version, day = schedule.plan_version, schedule.training_day
        sport = activity.locate(Sport.objects.all(), slug='strength')
        execution = WorkoutExecution.objects.create(
            owner_id=owner, sport=sport, client_id=body['client_id'], plan_version=version, training_day=day,
            started_at=start, ended_at=end, elapsed_seconds=int(seconds), notes=body['notes'],
            title=version.title if version else 'Workout', create_fingerprint=digest, scheduled_training=schedule,
        )
        movements, results = {}, []
        for row in body['results']:
            movement = movements.get(row['movement_id'])
            if movement is None:
                movement = movements[row['movement_id']] = movement_for(execution, row)
            results.append(ExerciseResult(
                execution=execution, movement=movement, client_id=row['client_id'],
                set_number=row['set_number'], schema=row['schema'], **row['metrics'],
            ))
        ExerciseResult.objects.bulk_create(results)
        activity.create_activity(
            owner=owner, sport=sport, start=start, duration=int(seconds), title=execution.title, notes=execution.notes,
            source='EXECUTION', execution=execution, timestamp_basis='ACTUAL_START',
        )
        if schedule is not None:
            update_schedule(schedule, {'status': 'COMPLETED', 'effective_execution': execution})
    mappings = [{'id': str(pk), 'client_id': str(uuid)} for pk, uuid in
                execution.results.order_by('movement__position', 'set_number').values_list('pk', 'client_id')]
    return status, {**workout_summary(execution), 'result_id_map': mappings}, {
        'Location': f'/api/v2/workout-executions/{execution.pk}/',
    }


def workout_summary(execution):
    record = execution.activityrecord
    result_count = execution.summary_results if hasattr(execution, 'summary_results') else execution.results.count()
    movement_count = execution.summary_movements if hasattr(execution, 'summary_movements') else execution.movements.count()
    return {
        'id': str(execution.pk), 'client_id': str(execution.client_id), 'sport': 'strength',
        'started_at': utc_timestamp(execution.started_at), 'ended_at': utc_timestamp(execution.ended_at),
        'duration_seconds': execution.elapsed_seconds, 'title': execution.title,
        'plan_version_id': wire_id(execution.plan_version_id), 'training_day_id': wire_id(execution.training_day_id),
        'scheduled_training_id': wire_id(execution.scheduled_training_id), 'activity_id': str(record.pk),
        'legacy_workout_id': str(record.legacy_link.workout_log_id),
        'result_count': result_count, 'movement_count': movement_count,
        **activity.effective_fields(record), 'state': 'COMPLETED' if record.state == 'RECORDED' else record.state,
    }


def result_metrics(result):
    if result.schema == 'timed_hold.v1':
        return {'hold_seconds': result.hold_seconds}
    if result.schema == 'weighted_reps.v1':
        return {'reps': result.reps, 'load_kg': format(result.load_kg, '.3f') if result.load_kg is not None else None}
    return {'reps': result.reps}


def workout_detail(execution):
    movements = list(execution.movements.select_related(
        'exercise_revision', 'prescription__version',
    ).order_by('position'))
    by_id = {row.pk: row for row in movements}
    results = []
    for row in execution.results.order_by('movement__position', 'set_number'):
        movement = by_id[row.movement_id]
        results.append({
            'id': str(row.pk), 'client_id': str(row.client_id), 'movement_id': str(movement.movement_id),
            'exercise_id': str(movement.exercise_id), 'prescription_id': wire_id(movement.prescription_id),
            'replaces_prescription_id': wire_id(movement.replaces_prescription_id),
            'catalog_revision': wire_id(movement.selected_catalog_revision_id), 'exercise_position': movement.position,
            'set_number': row.set_number, 'schema': row.schema, 'metrics': result_metrics(row),
        })
    return {
        **workout_summary(execution), 'notes': execution.notes, 'created_at': utc_timestamp(execution.created_at),
        'results': results, 'movement_snapshots': [{
            'movement_id': str(row.movement_id), 'snapshot': {
                'exercise_id': str(row.exercise_id), 'exercise_revision_id': str(row.exercise_revision_id),
                'catalog_revision': str(row.selected_catalog_revision_id or row.prescription.version.catalog_revision_id),
                'name': row.exercise_revision.name, 'modality': row.exercise_revision.modality, 'schema': row.schema,
            },
        } for row in movements],
    }
