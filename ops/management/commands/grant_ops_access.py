"""Grant ``ops.*`` permissions to a user account (owner tool).

Usage::

    python manage.py grant_ops_access <username> [--perm view_ops] [--perm manage_services]

``view_ops`` is the only permission the read-only Operations Center
checks.  ``manage_services`` and ``emergency`` are reserved for later
stages — grant them only when the corresponding features ship.

This command is the documented, auditable alternative to editing
``auth_user_user_permissions`` by hand; it never touches ``is_staff``.
"""

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.contrib.contenttypes.models import ContentType
from django.core.management.base import BaseCommand, CommandError

from ops.models import OperationsAccess

VALID_PERMS = {'view_ops', 'manage_services', 'emergency'}


class Command(BaseCommand):
    help = 'Grant Operations Center permissions to a user.'

    def add_arguments(self, parser):
        parser.add_argument('username')
        parser.add_argument('--perm', action='append', dest='perms',
                            choices=sorted(VALID_PERMS),
                            help='Permission to grant (repeatable; '
                                 'default: view_ops)')

    def handle(self, *args, **options):
        User = get_user_model()
        try:
            user = User.objects.get(username=options['username'])
        except User.DoesNotExist:
            raise CommandError(f'No user named {options["username"]!r}.')

        ctype = ContentType.objects.get_for_model(OperationsAccess)
        wanted = options['perms'] or ['view_ops']
        granted = []
        for codename in wanted:
            perm = Permission.objects.filter(
                content_type=ctype, codename=codename).first()
            if perm is None:
                raise CommandError(
                    f'Permission ops.{codename} does not exist — '
                    'run migrations first.')
            if user.has_perm(f'ops.{codename}'):
                self.stdout.write(f'{user.username} already has ops.{codename}')
                continue
            user.user_permissions.add(perm)
            granted.append(f'ops.{codename}')

        # Clear the permission cache so the change applies immediately.
        if hasattr(user, '_perm_cache'):
            del user._perm_cache
        if granted:
            self.stdout.write(self.style.SUCCESS(
                f'Granted {", ".join(granted)} to {user.username}'))
        else:
            self.stdout.write('No changes.')
