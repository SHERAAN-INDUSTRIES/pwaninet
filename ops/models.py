from django.conf import settings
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
            ('manage_services', 'Can start, stop and restart services'),
            ('emergency', 'Can use emergency operations (reserved)'),
        ]
        verbose_name = 'Operations access'
        verbose_name_plural = 'Operations access'


class OpsActionRecord(models.Model):
    """Django-side audit record for a privileged service action (WP20).

    One row per action *request* submitted through the BFF.  The agent's
    action id is stored so status polling can reconcile the terminal
    result; the agent remains the execution authority — this table is the
    durable, user-attributed audit trail ordinary app users cannot write.
    """

    action_id = models.CharField(max_length=64, unique=True)
    service_id = models.CharField(max_length=64, db_index=True)
    action = models.CharField(max_length=32)
    actor_username = models.CharField(max_length=150)
    agent_actor = models.CharField(max_length=120, blank=True)
    request_id = models.CharField(max_length=80, blank=True)
    status = models.CharField(max_length=16, default='requested',
                              db_index=True)
    exit_code = models.IntegerField(null=True, blank=True)
    detail = models.TextField(blank=True)
    verification = models.JSONField(default=dict, blank=True)
    requested_at = models.DateTimeField(auto_now_add=True, db_index=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-requested_at']
        verbose_name = 'Operations action record'
        verbose_name_plural = 'Operations action records'

    def __str__(self):
        return f'{self.service_id}:{self.action} ({self.status})'


class OpsIncidentAck(models.Model):
    """Per-user acknowledgement of a derived incident (WP16).

    Acknowledgement is presentation state only — it never resolves the
    underlying condition; the agent's tracker resolves on verified
    recovery.
    """

    incident_id = models.CharField(max_length=64, db_index=True)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
        related_name='ops_incident_acks')
    acknowledged_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['incident_id', 'user'],
                                    name='ops_incident_ack_unique'),
        ]
        verbose_name = 'Operations incident acknowledgement'
        verbose_name_plural = 'Operations incident acknowledgements'
