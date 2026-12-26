"""Roles:

* Visitor: public pages only.
* User (any registered account): their own profile, logs and plan.
* Content editor (staff + this group): tips and doctors in the admin.
* Superuser: everything.
"""

CONTENT_EDITORS = 'Content editors'


def create_roles(sender, using, **kwargs):
    """Runs after every `migrate`."""
    from django.contrib.auth.models import Group, Permission

    group, _ = Group.objects.using(using).get_or_create(name=CONTENT_EDITORS)
    group.permissions.add(*Permission.objects.using(using).filter(
        content_type__app_label='mainapp', content_type__model__in=['tip', 'doctor'],
    ))
