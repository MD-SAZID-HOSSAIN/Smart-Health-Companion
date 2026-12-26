from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ('mainapp', '0017_hashed_reset_codes_and_rate_limits'),
    ]

    operations = [
        # Reset codes only lived for five minutes; password reset now uses signed links.
        migrations.DeleteModel(name='PasswordResetOTP'),
        migrations.CreateModel(
            name='PendingSignup',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('user', models.OneToOneField(on_delete=django.db.models.deletion.CASCADE,
                                              related_name='pending_signup', to=settings.AUTH_USER_MODEL)),
            ],
        ),
    ]
