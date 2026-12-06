"""Export deterministic client views of the complete myGym OpenAPI contract."""

import argparse
from copy import deepcopy
from pathlib import Path

import yaml
from django.conf import settings
from drf_spectacular.validation import validate_schema


PROFILES = ('customer', 'business', 'administration', 'diagnostics')
METHODS = {'get', 'put', 'post', 'delete', 'options', 'head', 'patch', 'trace'}


def audiences(path):
    if path.startswith('/api/v1/auth/'):
        return {'customer', 'business', 'administration'}
    if path.startswith('/api/v1/control/'):
        return {'administration'}
    if path.startswith(('/api/v1/owner/', '/api/v1/operations/', '/api/owner/')):
        return {'business'}
    if path.startswith('/api/gyms/{slug}/images/'):
        return {'business'}
    if path.startswith(('/api/v1/customer/', '/api/v1/fitness/', '/api/v1/gyms/', '/api/fitness/', '/api/gyms/')):
        return {'customer'}
    if path.startswith(('/api/demo/', '/api/email/', '/api/security/')) or path in {
        '/api/health/', '/api/ready/', '/api/schema/', '/api/docs/', '/api/redoc/',
    }:
        return {'diagnostics'}
    raise ValueError(f'Classify the API route before exporting it: {path}')


def component_refs(node):
    if isinstance(node, dict):
        for key, value in node.items():
            if key == '$ref' and isinstance(value, str) and value.startswith('#/components/'):
                section, name, *_ = value.removeprefix('#/components/').split('/')
                yield section, name.replace('~1', '/').replace('~0', '~')
            elif key == 'security' and isinstance(value, list):
                for requirement in value:
                    yield from (('securitySchemes', name) for name in requirement)
            else:
                yield from component_refs(value)
    elif isinstance(node, list):
        for item in node:
            yield from component_refs(item)


def export_profile(source, profile):
    document = deepcopy(source)
    document['info']['title'] += f' ({profile})'
    document['paths'] = {
        path: methods for path, methods in document['paths'].items() if profile in audiences(path)
    }
    components = document.pop('components', {})
    pending = list(component_refs(document))
    selected = {}
    while pending:
        section, name = pending.pop()
        if name in selected.setdefault(section, {}):
            continue
        component = components[section][name]
        selected[section][name] = component
        pending.extend(component_refs(component))
    document['components'] = {
        section: {name: value for name, value in values.items() if name in selected.get(section, {})}
        for section, values in components.items() if section in selected
    }
    active_tags = {
        tag for methods in document['paths'].values()
        for method, operation in methods.items() if method in METHODS
        for tag in operation.get('tags', [])
    }
    if 'tags' in document:
        document['tags'] = [tag for tag in document['tags'] if tag['name'] in active_tags]
    return document


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--schema', type=Path, default=Path('openapi/mygym-v1.yaml'))
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if not settings.configured:
        settings.configure()
    schema = yaml.safe_load(args.schema.read_text(encoding='utf-8'))
    args.output.mkdir(parents=True, exist_ok=True)
    for profile in PROFILES:
        document = export_profile(schema, profile)
        validate_schema(document)
        output = args.output / f'mygym-v1-{profile}.yaml'
        output.write_text(yaml.safe_dump(document, sort_keys=False, allow_unicode=True), encoding='utf-8', newline='\n')
        operations = sum(method in METHODS for methods in document['paths'].values() for method in methods)
        print(f'{profile}: {len(document["paths"])} paths, {operations} operations')


if __name__ == '__main__':
    main()
