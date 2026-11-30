"""Django admin integration for ``ops.*`` permissions (VOPS-01/02).

``OperationsAccess`` is an anchor model with no rows — the permissions
live on ``auth_permission`` and are assigned per user through
``user.user_permissions``.  This module gives superusers a dedicated
"Operations Center" fieldset on the user change form plus a changelist
filter, so access can be granted and revoked without shell commands.
The ``manage.py grant_ops_access`` / ``revoke_ops_access`` commands remain
available for automation.
"""

from __future__ import annotations

from django import forms
from django.contrib import admin
from django.contrib.auth.forms import UserChangeForm
from django.contrib.auth.models import Permission
from django.contrib.contenttypes.models import ContentType

from .models import OperationsAccess

OPS_PERMISSION_FIELDS = {
    'view_ops': 'ops_view_ops',
    'manage_services': 'ops_manage_services',
    'emergency': 'ops_emergency',
}

_OPS_LABELS = {
    'view_ops': 'View the Operations Center',
    'manage_services': 'Manage monitored services (reserved)',
    'emergency': 'Emergency operations access (reserved)',
}


def _ops_content_type() -> ContentType:
    return ContentType.objects.get_for_model(OperationsAccess)


def _ops_permissions() -> dict[str, Permission]:
    return {
        p.codename: p
        for p in Permission.objects.filter(
            content_type=_ops_content_type(),
            codename__in=OPS_PERMISSION_FIELDS,
        )
    }


def sync_ops_permissions(user, desired_codenames) -> None:
    """Add/remove ``ops.*`` user_permissions so the granted set equals
    ``desired_codenames``.  Unrelated permissions are never touched."""
    perms = _ops_permissions()
    current = set(
        user.user_permissions.filter(
            pk__in=[p.pk for p in perms.values()],
        ).values_list('codename', flat=True)
    )
    desired = set(desired_codenames) & set(perms)
    for codename, perm in perms.items():
        has = codename in desired
        has_now = codename in current
        if has and not has_now:
            user.user_permissions.add(perm)
        elif has_now and not has:
            user.user_permissions.remove(perm)


class OpsAccessForm(UserChangeForm):
    """User change form with dedicated ops.* permission checkboxes.

    The checkboxes map 1:1 onto ``user_permissions`` rows for the
    ``ops.operationsaccess`` content type; saving adds/removes only the
    ops permissions and never touches unrelated user permissions.
    """

    ops_view_ops = forms.BooleanField(
        label=_OPS_LABELS['view_ops'], required=False)
    ops_manage_services = forms.BooleanField(
        label=_OPS_LABELS['manage_services'], required=False)
    ops_emergency = forms.BooleanField(
        label=_OPS_LABELS['emergency'], required=False)

    class Meta(UserChangeForm.Meta):
        pass

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.pk:
            granted = set(
                self.instance.user_permissions.filter(
                    content_type=_ops_content_type(),
                ).values_list('codename', flat=True)
            )
            for codename, field_name in OPS_PERMISSION_FIELDS.items():
                self.fields[field_name].initial = codename in granted

    def save(self, commit=True):
        user = super().save(commit=commit)
        if commit and user.pk:
            self._sync_ops_permissions(user)
        return user

    def _sync_ops_permissions(self, user) -> None:
        sync_ops_permissions(
            user,
            {
                codename
                for codename, field_name in OPS_PERMISSION_FIELDS.items()
                if self.cleaned_data.get(field_name)
            },
        )


class OpsAccessFilter(admin.SimpleListFilter):
    """Changelist filter: users with or without any ``ops.*`` permission."""

    title = 'operations access'
    parameter_name = 'ops_access'

    def lookups(self, request, model_admin):
        return [
            ('yes', 'Has operations access'),
            ('no', 'No operations access'),
        ]

    def queryset(self, request, queryset):
        value = self.value()
        if value not in {'yes', 'no'}:
            return queryset
        ops_perms = Permission.objects.filter(
            content_type=_ops_content_type(),
            codename__in=OPS_PERMISSION_FIELDS,
        )
        if value == 'yes':
            return queryset.filter(user_permissions__in=ops_perms).distinct()
        return queryset.exclude(user_permissions__in=ops_perms)
