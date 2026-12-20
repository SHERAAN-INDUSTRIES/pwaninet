from django.db import migrations


def forwards(apps, schema_editor):
    GoogleAccount = apps.get_model('users', 'GoogleAccount')
    SocialAccount = apps.get_model('users', 'SocialAccount')
    for google in GoogleAccount.objects.all().iterator():
        SocialAccount.objects.get_or_create(
            provider='google',
            provider_uid=google.sub,
            defaults={
                'user_id': google.user_id,
                'email': google.email or '',
                'email_verified': bool(google.email_verified),
                'extra_data': {
                    'hosted_domain': google.hosted_domain or '',
                },
                'link_method': google.link_method,
                'created_at': google.created_at,
                'last_login_at': google.last_login_at,
            },
        )


def backwards(apps, schema_editor):
    # Keep SocialAccount rows; GoogleAccount remains the source of truth.
    pass


class Migration(migrations.Migration):
    dependencies = [
        ('users', '0043_social_account'),
    ]

    operations = [
        migrations.RunPython(forwards, backwards),
    ]
