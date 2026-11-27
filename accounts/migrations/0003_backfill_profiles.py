from django.db import migrations


def backfill_profiles(apps, schema_editor):
    User = apps.get_model('accounts', 'User')
    Profile = apps.get_model('accounts', 'StudentProfile')
    database = schema_editor.connection.alias
    for user_id in User.objects.using(database).filter(profile__isnull=True).values_list('pk', flat=True).iterator():
        Profile.objects.using(database).get_or_create(user_id=user_id)


class Migration(migrations.Migration):
    dependencies = [('accounts', '0002_user_token_version')]
    operations = [migrations.RunPython(backfill_profiles, migrations.RunPython.noop)]
