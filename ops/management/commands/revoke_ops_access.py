"""Revoke ``ops.*`` permissions from a user account (owner tool).

Usage::

    python manage.py revoke_ops_access <username> [--perm view_ops]

Revokes all ``ops.*`` permissions when ``--perm`` is omitted.
"""

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.contrib.contenttypes.models import ContentType
from django.core.management.base import BaseCommand, CommandError

from ops.models import OperationsAccess

VALID_PERMS = {'view_ops', 'manage_services', 'emergency'}


class Command(BaseCommand):
    help = 'Revoke Operations Center permissions from a user.'

    def add_arguments(self, parser):
        parser.add_argument('username')
        parser.add_argument('--perm', action='append', dest='perms',
                            choices=sorted(VALID_PERMS))

    def handle(self, *args, **options):
        User = get_user_model()
        try:
            user = User.objects.get(username=options['username'])
        except User.DoesNotExist:
            raise CommandError(f'No user named {options["username"]!r}.')

        ctype = ContentType.objects.get_for_model(OperationsAccess)
        perms = Permission.objects.filter(content_type=ctype)
        if options['perms']:
            perms = perms.filter(codename__in=options['perms'])
        removed = list(user.user_permissions.filter(
            content_type=ctype).values_list('codename', flat=True))
        user.user_permissions.remove(*perms)
        if hasattr(user, '_perm_cache'):
            del user._perm_cache
        if removed:
            self.stdout.write(self.style.SUCCESS(
                f'Revoked ops.{", ops.".join(removed)} from {user.username}'))
        else:
            self.stdout.write('No ops permissions to revoke.')
