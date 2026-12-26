from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


def activate_pending_accounts(apps, schema_editor):
    """Accounts waiting for confirmation may now sign in; they verify afterwards."""
    PendingSignup = apps.get_model('mainapp', 'PendingSignup')
    User = apps.get_model('auth', 'User')
    User.objects.filter(pk__in=PendingSignup.objects.values('user_id')).update(is_active=True)


class Migration(migrations.Migration):

    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ('mainapp', '0018_emailed_links_replace_codes'),
    ]

    operations = [
        migrations.RunPython(activate_pending_accounts, migrations.RunPython.noop),
        migrations.DeleteModel(name='PendingSignup'),
        migrations.CreateModel(
            name='VerifiedEmail',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('email', models.EmailField(max_length=254, unique=True)),
                ('verified_at', models.DateTimeField(auto_now=True)),
                ('user', models.OneToOneField(on_delete=django.db.models.deletion.CASCADE,
                                              related_name='verified_email', to=settings.AUTH_USER_MODEL)),
            ],
        ),
    ]
