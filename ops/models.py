from django.db import models


class OperationsAccess(models.Model):
    """Anchor model carrying the dedicated ``ops.*`` permissions.

    The table intentionally holds no rows — it exists so Django's auth
    framework has a content type to attach ``ops.view_ops`` and the
    reserved management permissions to.  Access is granted per-user via
    ``user.user_permissions`` (Django admin or
    ``manage.py grant_ops_access``); ``is_staff`` alone never implies it.
    """

    class Meta:
        managed = True
        default_permissions = ()
        permissions = [
            ('view_ops', 'Can view the Operations Center'),
            ('manage_services', 'Can manage monitored services (reserved)'),
            ('emergency', 'Can use emergency operations (reserved)'),
        ]
        verbose_name = 'Operations access'
        verbose_name_plural = 'Operations access'
