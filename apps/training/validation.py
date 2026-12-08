from decimal import Decimal

from apps.api.v2 import parse_id, invalid

from .transport import client_uuid


def title(raw):
    value = raw.strip()
    if not value:
        raise invalid('Title cannot be blank.')
    return value


def plan_create(body):
    return {**body, 'client_id': client_uuid(body['client_id']), 'title': title(body['title'])}


def version_create(body):
    previous = body['previous_version_id']
    if previous is not None:
        parse_id(previous)
    return {**body, 'client_id': client_uuid(body['client_id'])}


def _contiguous(rows, field, start):
    ordered = sorted(rows, key=lambda row: row[field])
    if [row[field] for row in ordered] != list(range(start, start + len(ordered))):
        raise invalid(f'{field} must be unique and contiguous.')
    return ordered


def draft_put(body):
    parse_id(body['catalog_revision'])
    day_ids, prescription_ids = set(), set()
    days = _contiguous(body['days'], 'day_number', 1)
    if sum(len(day['prescriptions']) for day in days) > 500:
        raise invalid('A plan version may contain at most 500 prescriptions.')
    for day in days:
        day['client_id'] = client_uuid(day['client_id'])
        if day['client_id'] in day_ids:
            raise invalid('Day client IDs must be unique.')
        day_ids.add(day['client_id'])
        day['title'] = title(day['title'])
        day['preferred_weekdays'] = sorted(day.get('preferred_weekdays', []))
        day['prescriptions'] = _contiguous(day['prescriptions'], 'position', 0)
        for prescription in day['prescriptions']:
            prescription['client_id'] = client_uuid(prescription['client_id'])
            if prescription['client_id'] in prescription_ids:
                raise invalid('Prescription client IDs must be unique in a version.')
            prescription_ids.add(prescription['client_id'])
            parse_id(prescription['exercise_id'])
            if prescription['schema'] == 'weighted_reps.v1':
                metrics = prescription['prescription']
                load = metrics.setdefault('load_kg', None)
                if load is not None and Decimal(load) > 2000:
                    raise invalid('Weight target must be at most 2000 kg.')
    return {**body, 'title': title(body['title']), 'days': days}
