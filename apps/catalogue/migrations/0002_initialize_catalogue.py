from django.db import migrations


def initialize(apps, schema_editor):
    using = schema_editor.connection.alias
    pointer = apps.get_model('catalogue', 'CurrentCatalog').objects.using(using)
    if pointer.filter(pk=1).exists():
        return
    sport = apps.get_model('catalogue', 'Sport')
    revision = apps.get_model('catalogue', 'CatalogRevision').objects.using(using).create(reason='Initial sport taxonomy')
    sport.objects.using(using).bulk_create([
        sport(slug=slug, canonical_name=name)
        for slug, name in (
            ('strength', 'Strength'), ('running', 'Running'), ('cycling', 'Cycling'),
            ('swimming', 'Swimming'), ('tennis', 'Tennis'), ('football', 'Football'), ('other', 'Other'),
        )
    ])
    pointer.create(pk=1, revision=revision)


class Migration(migrations.Migration):
    dependencies = [('catalogue', '0001_initial')]
    operations = [migrations.RunPython(initialize, migrations.RunPython.noop)]
