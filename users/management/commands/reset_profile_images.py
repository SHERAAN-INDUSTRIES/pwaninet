"""VPERF-01 — reversible reset of profile/group image references.

Many ``profile_pic`` / ``group_pic`` / ``cover_photo`` rows point at objects
that do not exist in the current object-storage bucket, producing broken
images throughout the app. This command rewrites those references back to
the bundled defaults — it never deletes objects from storage.

Safety contract:

* Dry-run by DEFAULT; ``--apply`` is required to write anything.
* ``--mode missing-only`` (default) resets only references whose object is
  absent from storage; ``--mode all`` resets every reference (explicit
  owner-approved bulk reset).
* Every ``--apply`` run first writes a JSON backup of the original field
  names (``--backup`` to choose the path); ``--restore`` puts them back.
* Updates run inside a single transaction and are idempotent: re-running
  finds already-reset rows and changes nothing.
* ``--assign-covers`` (default on for ``--apply``) persists the deterministic
  bundled default cover ID for affected users/groups that have none.

Examples:

  python manage.py reset_profile_images                          # dry-run, users, missing-only
  python manage.py reset_profile_images --scope all --mode all    # dry-run everything
  python manage.py reset_profile_images --apply --backup /tmp/img-reset.json
  python manage.py reset_profile_images --restore /tmp/img-reset.json --apply
  python manage.py reset_profile_images --apply --scope groups --mode missing-only
"""
import json
import os

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from groups.models import Group
from pwaninet.default_assets import assign_cover_id
from users.models import User
from users.storage import DEFAULT_AVATAR_NAME

DEFAULT_BACKUP = os.path.join(
    'backups', 'vperf01-image-reset-%s.json' % timezone.now().strftime('%Y%m%dT%H%M%SZ'))

# (label, model, [(field_name, reset_value)]) — reset_value None means "clear".
SPECS = {
    'users': [(User, [('profile_pic', 'profile_pic/default_pic1.jpg')])],
    'groups': [(Group, [('group_pic', None), ('cover_photo', None)])],
}
COVER_KINDS = {'users': 'profile-cover', 'groups': 'group-cover'}


def _field_instance(obj, field_name):
    return getattr(obj, field_name)


def _object_missing(field_file):
    """True when the storage backend confirms the object is absent.

    Returns None when existence cannot be verified (storage errors are
    reported, never silently treated as missing).
    """
    name = getattr(field_file, 'name', '') or ''
    if not name:
        return False
    if name == DEFAULT_AVATAR_NAME:
        return False
    try:
        return not field_file.storage.exists(name)
    except Exception:
        return None


FIELD_RESETS = {
    (User.__name__, 'profile_pic'): 'profile_pic/default_pic1.jpg',
    (Group.__name__, 'group_pic'): None,
    (Group.__name__, 'cover_photo'): None,
}


def _collect(scope, mode):
    rows = []
    unverifiable = 0
    for label, model_entries in SPECS.items():
        if scope != 'all' and scope != label:
            continue
        for model, fields in model_entries:
            for obj in model.objects.all():
                for field_name, reset_value in fields:
                    field_file = _field_instance(obj, field_name)
                    name = getattr(field_file, 'name', '') or ''
                    if mode == 'all':
                        done = (not name) if reset_value is None else name == reset_value
                        if not done:
                            rows.append({
                                'scope': label, 'model': model.__name__,
                                'pk': obj.pk, 'field': field_name,
                                'old_name': name or None,
                            })
                    else:
                        missing = _object_missing(field_file)
                        if missing is None:
                            unverifiable += 1
                        elif missing:
                            rows.append({
                                'scope': label, 'model': model.__name__,
                                'pk': obj.pk, 'field': field_name,
                                'old_name': name or None,
                            })
    return rows, unverifiable


def _backup_path(value):
    return value or DEFAULT_BACKUP


class Command(BaseCommand):
    help = 'Reversibly reset missing/broken profile and group image references to bundled defaults.'

    def add_arguments(self, parser):
        parser.add_argument('--apply', action='store_true',
                            help='Write changes. Without this flag the command is a dry-run.')
        parser.add_argument('--scope', choices=['users', 'groups', 'all'],
                            default='users', help='Which records to scan (default: users).')
        parser.add_argument('--mode', choices=['missing-only', 'all'],
                            default='missing-only',
                            help='missing-only resets only absent objects; all resets every reference.')
        parser.add_argument('--backup', default=None,
                            help='Backup JSON path (default: backups/vperf01-image-reset-<ts>.json).')
        parser.add_argument('--restore', default=None, metavar='PATH',
                            help='Restore original references from a backup file instead of resetting.')
        parser.add_argument('--no-assign-covers', action='store_true',
                            help='Do not persist bundled default cover IDs for affected records.')

    def handle(self, *args, **options):
        apply_changes = options['apply']
        scope = options['scope']
        mode = options['mode']

        if options['restore']:
            self._restore(options['restore'], apply_changes)
            return

        rows, unverifiable = _collect(scope, mode)
        self.stdout.write(
            f"scope={scope} mode={mode} candidates={len(rows)} "
            f"unverifiable={unverifiable} apply={apply_changes}")
        for row in rows[:50]:
            self.stdout.write(
                f"  {row['scope']} {row['model']}#{row['pk']} "
                f"{row['field']}: {row['old_name']}")
        if len(rows) > 50:
            self.stdout.write(f"  … and {len(rows) - 50} more")

        if not apply_changes:
            self.stdout.write('Dry-run only. Re-run with --apply to write changes.')
            return
        if not rows:
            self.stdout.write('Nothing to reset.')
            return

        backup_path = _backup_path(options['backup'])
        os.makedirs(os.path.dirname(os.path.abspath(backup_path)), exist_ok=True)
        backup = {
            'created_at': timezone.now().isoformat(),
            'scope': scope,
            'mode': mode,
            'entries': rows,
        }
        with open(backup_path, 'w') as fh:
            json.dump(backup, fh, indent=2)
        self.stdout.write(f'Backup written: {backup_path}')

        updated = self._apply(rows, assign_covers=not options['no_assign_covers'])
        self.stdout.write(self.style.SUCCESS(
            f'Applied: {updated} image reference(s) reset across {len(rows)} candidate(s).'))

    def _apply(self, rows, assign_covers):
        models = {'User': User, 'Group': Group}
        updated = 0
        with transaction.atomic():
            for row in rows:
                model = models[row['model']]
                obj = model.objects.filter(pk=row['pk']).first()
                if obj is None:
                    continue
                field_name = row['field']
                setattr(obj, field_name, FIELD_RESETS[(row['model'], field_name)])
                obj.save(update_fields=[field_name])
                updated += 1
                if assign_covers:
                    kind = COVER_KINDS[row['scope']]
                    if getattr(obj, 'default_cover_id', None) is None:
                        assign_cover_id(obj, kind)
        return updated

    def _restore(self, path, apply_changes):
        try:
            with open(path) as fh:
                backup = json.load(fh)
        except (OSError, ValueError) as exc:
            raise CommandError(f'Cannot read backup {path}: {exc}')
        entries = backup.get('entries')
        if not isinstance(entries, list):
            raise CommandError('Backup file has no entries list.')
        self.stdout.write(f"restore candidates={len(entries)} apply={apply_changes}")
        for row in entries[:50]:
            self.stdout.write(
                f"  {row.get('scope')} {row.get('model')}#{row.get('pk')} "
                f"{row.get('field')} -> {row.get('old_name')}")
        if not apply_changes:
            self.stdout.write('Dry-run only. Re-run with --apply to restore.')
            return
        models = {'User': User, 'Group': Group}
        restored = 0
        with transaction.atomic():
            for row in entries:
                model = models.get(row.get('model'))
                if model is None:
                    continue
                obj = model.objects.filter(pk=row.get('pk')).first()
                if obj is None:
                    continue
                setattr(obj, row['field'], row.get('old_name'))
                obj.save(update_fields=[row['field']])
                restored += 1
        self.stdout.write(self.style.SUCCESS(f'Restored {restored} image reference(s).'))
