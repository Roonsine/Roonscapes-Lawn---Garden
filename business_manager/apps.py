from django.apps import AppConfig
from django.db.models.signals import post_migrate

STAFF_GROUP_NAME = 'Staff'
GUEST_GROUP_NAME = 'Guest'
STAFF_PERMISSION_MODELS = ('customer', 'property', 'quote', 'invoice', 'transaction')
GUEST_PERMISSION_MODELS = STAFF_PERMISSION_MODELS


def grant_group_permissions(group_name, actions, models_list):
    """Give a group the chosen rights on this app's tables."""
    from django.contrib.auth.models import Group, Permission

    codenames = [
        f'{action}_{model}'
        for model in models_list
        for action in actions
    ]
    permissions = Permission.objects.filter(
        content_type__app_label='business_manager',
        codename__in=codenames,
    )
    group, _ = Group.objects.get_or_create(name=group_name)
    group.permissions.set(permissions)


def grant_staff_permissions(sender, **kwargs):
    """Give the Staff group edit rights and the Guest group view-only rights."""
    grant_group_permissions(STAFF_GROUP_NAME, ('view', 'add', 'change'), STAFF_PERMISSION_MODELS)
    grant_group_permissions(GUEST_GROUP_NAME, ('view',), GUEST_PERMISSION_MODELS)


class BusinessManagerConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'business_manager'

    def ready(self):
        from . import signals

        post_migrate.connect(grant_staff_permissions, sender=self)
