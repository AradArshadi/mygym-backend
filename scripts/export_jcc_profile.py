"""Project approved JCC v2 operations onto the routes present in this backend."""
import argparse
import os
import re
import sys
from pathlib import Path

import django
import yaml
from django.urls import Resolver404, resolve


def refs(node):
    if isinstance(node, dict):
        for key, value in node.items():
            if key == '$ref' and value.startswith('#/components/'):
                yield tuple(value.split('/')[2:])
            else:
                yield from refs(value)
    elif isinstance(node, list):
        for item in node:
            yield from refs(item)


def export(source):
    paths = {}
    for path, methods in source['paths'].items():
        try:
            route = resolve(re.sub(r'\{[^}]+\}', '1', path))
        except Resolver404:
            continue
        if route.func.__module__ == 'apps.catalogue.views':
            exposed = {'get': methods['get']['operationId']}
        else:
            exposed = getattr(route.func, 'jcc_operations', {})
        for method, operation_id in exposed.items():
            operation = methods.get(method)
            if not operation or operation['operationId'] != operation_id:
                raise ValueError(f'Route mismatch: {path} {method} {operation_id}')
            paths.setdefault(path, {})[method] = operation

    if sum(map(len, paths.values())) != 31:
        raise ValueError('Expected six T1, eleven T2, eight T3 and six T4 operations.')
    discovered = set()
    pending = list(refs(paths))
    while pending:
        section, name = pending.pop()
        if (section, name) in discovered:
            continue
        discovered.add((section, name))
        pending.extend(refs(source['components'][section][name]))
    discovered.add(('securitySchemes', 'sessionCookie'))
    components = {
        section: {name: value for name, value in entries.items() if (section, name) in discovered}
        for section, entries in source['components'].items()
    }
    profile = {key: value for key, value in source.items() if key not in {'paths', 'components'}}
    profile['info'] = {
        **source['info'],
        'title': 'myGym v2 — Local T1 through T4 API',
        'description': 'Implemented operation subset of the JCC-001 0.1.0-rc.2 package. '
        'Routes require opt-in local settings. Payload and infrastructure limits remain provisional.',
    }
    profile['x-contract-status'] = 'LOCAL_IMPLEMENTATION_PROFILE'
    return profile | {'paths': paths, 'components': {section: entries for section, entries in components.items() if entries}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--candidate', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'core.settings')
    django.setup()
    source = yaml.safe_load(args.candidate.read_text(encoding='utf-8'))
    args.output.write_text(yaml.safe_dump(export(source), sort_keys=False, allow_unicode=True), encoding='utf-8')


if __name__ == '__main__':
    main()
