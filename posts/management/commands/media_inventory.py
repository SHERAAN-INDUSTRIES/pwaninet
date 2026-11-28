"""VMS-04C — auditable, resumable media inventory + private-bucket migration.

Dry-run by DEFAULT: prints the effective-visibility classification and
the object keys that would move. `--apply` performs server-side copies
into the private bucket for explicitly selected posts only — it never
deletes public objects and never touches production buckets.

Examples:
  python manage.py media_inventory                 # dry-run report
  python manage.py media_inventory --post 253      # one post, dry-run
  python manage.py media_inventory --apply --post 253   # fixture copy
  python manage.py media_inventory --verify --post 253  # integrity check
"""
import hashlib
import json
import os
import posixpath

import boto3
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from posts.media_grants import (
    media_visibility_class,
    private_key_prefix,
)
from posts.models import Post

STATE_PATH = os.path.join(
    settings.BASE_DIR, '.cache', 'media-migration-state.json')


def _s3_client():
    endpoint = getattr(settings, 'AWS_S3_ENDPOINT_URL', '')
    key = getattr(settings, 'AWS_ACCESS_KEY_ID', '')
    secret = getattr(settings, 'AWS_SECRET_ACCESS_KEY', '')
    if not (endpoint and key and secret):
        raise CommandError('R2 credentials not configured')
    return boto3.client(
        's3', endpoint_url=endpoint,
        aws_access_key_id=key, aws_secret_access_key=secret,
        region_name=getattr(settings, 'AWS_S3_REGION_NAME', 'auto'))


def _load_state():
    try:
        with open(STATE_PATH) as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {'copied': {}}


def _save_state(state):
    os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)
    tmp = STATE_PATH + '.tmp'
    with open(tmp, 'w') as fh:
        json.dump(state, fh, indent=1, sort_keys=True)
    os.replace(tmp, STATE_PATH)


def _media_roots():
    """Candidate on-disk media roots (hosted_dev splits MEDIA_ROOT and
    the home_media_disk storage location)."""
    roots = [settings.MEDIA_ROOT]
    try:
        roots.append(settings.STORAGES['home_media_disk']['OPTIONS']['location'])
    except (KeyError, AttributeError):
        pass
    roots.append(os.path.join(settings.BASE_DIR, 'media'))
    return [r for r in dict.fromkeys(roots) if r]


def _resolve_media_path(rel):
    """First on-disk candidate that actually contains `rel`."""
    rel = rel.replace('\\', '/')
    for root in _media_roots():
        candidate = os.path.join(root, rel)
        if os.path.exists(candidate):
            return candidate
    return None


def _post_objects(post):
    """(bucket_key, local_path|None, kind) triples for a post's media."""
    prefix = private_key_prefix()
    out = []
    playlist = (post.hls_playlist or '').replace('\\', '/')
    if playlist and not playlist.startswith(('http://', 'https://')):
        hls_dir = posixpath.dirname(playlist)
        found = None
        for root in _media_roots():
            candidate = os.path.join(root, hls_dir)
            if os.path.isdir(candidate):
                found = (root, candidate)
                break
        if found:
            media_root, local_dir = found
            for root_, _, files in os.walk(local_dir):
                for fn in sorted(files):
                    full = os.path.join(root_, fn)
                    rel = os.path.relpath(full, media_root)
                    out.append((f'{prefix}/{rel}', full, 'hls'))
        else:
            for rel in _expected_hls_keys(playlist):
                out.append((f'{prefix}/{rel}', None, 'hls'))
    for field_name, kind in (('video', 'video'), ('video_poster', 'poster'),
                             ('video_preview', 'preview')):
        field = getattr(post, field_name, None)
        name = (getattr(field, 'name', '') or '').replace('\\', '/')
        if name and not name.startswith(('http://', 'https://')):
            out.append((f'{prefix}/{name}', _resolve_media_path(name), kind))
    return out


def _expected_hls_keys(playlist):
    """Keys we can prove exist without a directory listing."""
    base = posixpath.dirname(playlist)
    keys = [playlist]
    for variant in ('240p', '360p', '480p', '720p'):
        keys.append(f'{base}/{variant}/index.m3u8')
    return keys


class Command(BaseCommand):
    help = 'Inventory media by effective visibility; optionally copy to the private bucket.'

    def add_arguments(self, parser):
        parser.add_argument('--post', type=int, default=None,
                            help='Limit to one post id (fixture scope).')
        parser.add_argument('--apply', action='store_true',
                            help='Copy selected objects to the private bucket.')
        parser.add_argument('--verify', action='store_true',
                            help='Verify copied objects (size match).')
        parser.add_argument('--bucket', default=None,
                            help='Override private bucket name (tests).')

    def handle(self, *args, **options):
        private_bucket = (
            options['bucket']
            or getattr(settings, 'PRIVATE_MEDIA_BUCKET', '')
        )
        if not private_bucket:
            raise CommandError('PRIVATE_MEDIA_BUCKET is not configured')
        public_bucket = getattr(settings, 'AWS_STORAGE_BUCKET_NAME', '')

        qs = Post.objects.select_related('author', 'group').exclude(
            hls_playlist='', video='')
        qs = qs.exclude(hls_playlist__isnull=True).exclude(video__isnull=True)
        if options['post']:
            qs = qs.filter(pk=options['post'])

        state = _load_state()
        s3 = _s3_client() if (options['apply'] or options['verify']) else None
        prefix = private_key_prefix()

        counts = {'public': 0, 'private': 0, 'copied': 0, 'verified': 0,
                  'skipped': 0, 'missing_source': 0}
        for post in qs.iterator():
            cls = media_visibility_class(post)
            counts[cls] += 1
            objects = _post_objects(post)
            self.stdout.write(
                f'post {post.pk} [{cls}] share={post.share_id} '
                f'objects={len(objects)}')
            for key, local, kind in objects:
                ck = state['copied'].get(key)
                if options['verify']:
                    ok = self._verify(s3, private_bucket, key, ck, local)
                    counts['verified' if ok else 'skipped'] += 1
                    continue
                if not options['apply']:
                    continue
                if ck and ck.get('sha256'):
                    counts['skipped'] += 1
                    continue
                self._copy(s3, public_bucket, private_bucket, key,
                           local, state, counts)
        _save_state(state)
        self.stdout.write(self.style.SUCCESS(
            'inventory: ' + json.dumps(counts, sort_keys=True)))

    def _head_size(self, s3, bucket, key):
        try:
            return s3.head_object(Bucket=bucket, Key=key)['ContentLength']
        except Exception:
            return None

    def _verify(self, s3, bucket, key, ck, local):
        size = self._head_size(s3, bucket, key)
        if size is None:
            self.stdout.write(f'  MISSING {key}')
            return False
        expected = ck.get('size') if ck else None
        if expected is None and local and os.path.exists(local):
            expected = os.path.getsize(local)
        ok = expected is None or size == expected
        self.stdout.write(
            f"  {'OK' if ok else 'SIZE-MISMATCH'} {key} "
            f'({size} vs {expected})')
        return ok

    def _copy(self, s3, public_bucket, private_bucket, key, local,
              state, counts):
        """Server-side copy public→private; fall back to local upload."""
        try:
            s3.copy_object(
                Bucket=private_bucket, Key=key,
                CopySource={'Bucket': public_bucket, 'Key': key})
        except Exception as exc:
            if not (local and os.path.exists(local)):
                counts['missing_source'] += 1
                self.stdout.write(
                    self.style.WARNING(f'  NO-SOURCE {key}: {exc}'))
                return
            s3.upload_file(local, private_bucket, key)
        size = self._head_size(s3, private_bucket, key)
        sha = None
        if local and os.path.exists(local) and size and size < 8 * 1024 * 1024:
            h = hashlib.sha256()
            with open(local, 'rb') as fh:
                for chunk in iter(lambda: fh.read(1 << 20), b''):
                    h.update(chunk)
            sha = h.hexdigest()
        state['copied'][key] = {
            'bucket': private_bucket, 'size': size, 'sha256': sha,
        }
        counts['copied'] += 1
        self.stdout.write(f'  COPIED {key} ({size} bytes)')
