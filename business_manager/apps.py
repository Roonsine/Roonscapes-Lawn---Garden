from django.apps import AppConfig
from django.db.models.signals import post_migrate

STAFF_GROUP_NAME = 'Staff'
STAFF_PERMISSION_MODELS = ('customer', 'property', 'quote', 'invoice', 'transaction')


def grant_staff_permissions(sender, **kwargs):
    """Give the Staff group view, add and change rights on this app's tables."""
    from django.contrib.auth.models import Group, Permission

    codenames = [
        f'{action}_{model}'
        for model in STAFF_PERMISSION_MODELS
        for action in ('view', 'add', 'change')
    ]
    permissions = Permission.objects.filter(
        content_type__app_label='business_manager',
        codename__in=codenames,
    )
    group, _ = Group.objects.get_or_create(name=STAFF_GROUP_NAME)
    group.permissions.set(permissions)


class BusinessManagerConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'business_manager'

    def ready(self):
        from . import signals

        post_migrate.connect(grant_staff_permissions, sender=self)
