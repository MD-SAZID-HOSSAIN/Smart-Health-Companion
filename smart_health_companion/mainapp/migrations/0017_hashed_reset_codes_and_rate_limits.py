from django.db import migrations, models


def delete_old_codes(apps, schema_editor):
    """Old codes were stored in plain text and only live for five minutes."""
    apps.get_model('mainapp', 'PasswordResetOTP').objects.all().delete()


class Migration(migrations.Migration):

    dependencies = [
        ('mainapp', '0016_dailylog_is_ai_estimated'),
    ]

    operations = [
        migrations.RunPython(delete_old_codes, migrations.RunPython.noop),
        migrations.RemoveField(model_name='passwordresetotp', name='otp'),
        migrations.AddField(
            model_name='passwordresetotp',
            name='otp_hash',
            field=models.CharField(default='', max_length=64),
        ),
        migrations.AddField(
            model_name='passwordresetotp',
            name='attempts',
            field=models.PositiveSmallIntegerField(default=0),
        ),
        migrations.CreateModel(
            name='RateLimitHit',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('key', models.CharField(db_index=True, max_length=64)),
                ('expires_at', models.DateTimeField(db_index=True)),
            ],
        ),
    ]
