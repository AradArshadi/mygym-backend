from django.db import migrations


def backfill(apps, schema_editor):
    user = apps.get_model('accounts', 'User')
    preference = apps.get_model('accounts', 'AthletePreference')
    using = schema_editor.connection.alias
    ids = user.objects.using(using).order_by('pk').values_list('pk', flat=True).iterator(chunk_size=1000)
    batch = []
    for user_id in ids:
        batch.append(preference(user_id=user_id))
        if len(batch) == 1000:
            preference.objects.using(using).bulk_create(batch, ignore_conflicts=True)
            batch.clear()
    preference.objects.using(using).bulk_create(batch, ignore_conflicts=True)


class Migration(migrations.Migration):
    dependencies = [('accounts', '0002_athletepreference')]
    operations = [migrations.RunPython(backfill, migrations.RunPython.noop)]
