"""Conservative structure-manifest validation and scope normalization (M1).

No manifest is trusted merely because a canonical document exists. Chapter and
section scopes require a current reliable manifest matching the version's
canonical hash; all other statuses fail closed.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from .models import (
    VvlCanonicalDocument, VvlDocumentVersion, VvlStructureManifest,
)

MANIFEST_VERSION = 'structure-v1'
_CHAPTER_RE = re.compile(r'^\s*chapter\s+(\d+)\b', re.IGNORECASE)
_SCOPE_KINDS = frozenset({'whole_document', 'chapter', 'section', 'page_range'})
_SCOPE_KEYS = {
    'whole_document': {'kind'},
    'chapter': {'kind', 'chapter_number'},
    'section': {'kind', 'section_id'},
    'page_range': {'kind', 'page_from', 'page_to'},
}


class StructureError(ValueError):
    def __init__(self, code: str, message: str, *, reason: str = '',
                 details: dict | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.reason = reason
        self.details = {'reason': reason, **(details or {})}


def authoritative_canonical(version: VvlDocumentVersion):
    row = (VvlCanonicalDocument.objects
           .filter(version=version, schema_version='vvl-canonical/1.0')
           .order_by('-created_at', '-pk').first())
    if row is None:
        return None
    if (version.canonical_document_hash
            and row.canonical_document_hash != version.canonical_document_hash):
        return None
    return row


def build_structure_manifest(version: VvlDocumentVersion, *,
                             dry_run: bool = True) -> dict:
    """Derive a conservative manifest without mutating canonical content."""
    row = authoritative_canonical(version)
    if row is None:
        result = {
            'manifest_version': MANIFEST_VERSION,
            'canonical_hash': version.canonical_document_hash or '',
            'status': VvlStructureManifest.Status.UNAVAILABLE,
            'page_count': None,
            'chapters': [],
            'diagnostics': {'reason': 'canonical_unavailable'},
        }
        return _persist(version, result, dry_run)

    doc = row.canonical_json or {}
    document_block = doc.get('document') if isinstance(doc, dict) else None
    pages = doc.get('pages') if isinstance(doc, dict) else None
    elements = doc.get('elements') if isinstance(doc, dict) else None
    sections = doc.get('sections') if isinstance(doc, dict) else None
    if not (isinstance(document_block, dict) and isinstance(pages, list)
            and isinstance(elements, list) and isinstance(sections, list)):
        result = _base(version, None, VvlStructureManifest.Status.NEEDS_REPROCESS,
                       {'reason': 'malformed_canonical_structure'})
        return _persist(version, result, dry_run)

    page_count = document_block.get('page_count')
    if not isinstance(page_count, int) or isinstance(page_count, bool) \
            or page_count < 1:
        result = _base(version, None, VvlStructureManifest.Status.NEEDS_REPROCESS,
                       {'reason': 'invalid_page_count'})
        return _persist(version, result, dry_run)
    diagnostics = {'page_count': page_count, 'pages_observed': len(pages)}
    if len(pages) != page_count:
        result = _base(version, page_count,
                       VvlStructureManifest.Status.NEEDS_REPROCESS,
                       {**diagnostics, 'reason': 'page_count_mismatch'})
        return _persist(version, result, dry_run)

    elements_by_section: dict[str, list[dict]] = {}
    heading_sections: set[str] = set()
    for el in elements:
        if not isinstance(el, dict):
            continue
        sid = el.get('section_id')
        if isinstance(sid, str) and sid:
            elements_by_section.setdefault(sid, []).append(el)
            if el.get('element_type') == 'heading':
                heading_sections.add(sid)

    chapters = []
    parse_errors = []
    for section in sections:
        if not isinstance(section, dict):
            parse_errors.append('non_object_section')
            continue
        title = str(section.get('title') or '').strip()
        match = _CHAPTER_RE.match(title)
        if not match:
            continue
        number = int(match.group(1))
        sid = section.get('section_id')
        pr = section.get('page_range')
        if (not isinstance(sid, str) or not sid
                or not isinstance(pr, list) or len(pr) != 2
                or not all(isinstance(x, int) and not isinstance(x, bool)
                           for x in pr)):
            parse_errors.append(f'invalid_section_{number}')
            continue
        start, end = pr
        if start < 1 or end < start or end > page_count:
            parse_errors.append(f'invalid_page_range_{number}')
            continue
        section_elements = elements_by_section.get(sid, [])
        content = [e for e in section_elements
                   if e.get('element_type') not in ('heading',)]
        if not content:
            parse_errors.append(f'empty_section_{number}')
            continue
        if sid not in heading_sections:
            parse_errors.append(f'missing_heading_{number}')
            continue
        for el in section_elements:
            page_no = el.get('page_number')
            page_end = el.get('page_end')
            if isinstance(page_no, int) and not (start <= page_no <= end):
                parse_errors.append(f'element_page_outside_section_{number}')
                break
            if (isinstance(page_end, int)
                    and not (start <= page_end <= end)):
                parse_errors.append(f'element_page_outside_section_{number}')
                break
        chapters.append({
            'chapter_number': number,
            'label': title[:256],
            'page_start': start,
            'page_end': end,
            'section_ids': [sid],
        })

    numbers = [c['chapter_number'] for c in chapters]
    if parse_errors:
        status = VvlStructureManifest.Status.NEEDS_REPROCESS
        reason = parse_errors[0]
    elif not chapters:
        status = VvlStructureManifest.Status.NEEDS_REPROCESS
        reason = 'no_reliable_chapters'
    elif len(numbers) != len(set(numbers)):
        status = VvlStructureManifest.Status.NEEDS_REPROCESS
        reason = 'duplicate_chapter_numbers'
    elif any(a['page_end'] > b['page_start'] and a['page_start'] <= b['page_start']
             for a, b in zip(
                 sorted(chapters, key=lambda c: c['page_start']),
                 sorted(chapters, key=lambda c: c['page_start'])[1:])):
        status = VvlStructureManifest.Status.NEEDS_REPROCESS
        reason = 'overlapping_chapter_ranges'
    else:
        status = VvlStructureManifest.Status.RELIABLE
        reason = ''
    if reason:
        diagnostics['reason'] = reason
    if parse_errors:
        diagnostics['errors'] = parse_errors[:20]
    result = {
        'manifest_version': MANIFEST_VERSION,
        'canonical_hash': row.canonical_document_hash,
        'status': status,
        'page_count': page_count,
        'chapters': sorted(chapters, key=lambda c: c['chapter_number']),
        'diagnostics': diagnostics,
    }
    return _persist(version, result, dry_run)


def _base(version, page_count, status, diagnostics):
    return {
        'manifest_version': MANIFEST_VERSION,
        'canonical_hash': version.canonical_document_hash or '',
        'status': status,
        'page_count': page_count,
        'chapters': [],
        'diagnostics': diagnostics,
    }


def _persist(version, result: dict, dry_run: bool):
    if dry_run:
        return result
    from django.db import transaction
    from django.utils import timezone
    with transaction.atomic():
        existing = (VvlStructureManifest.objects
                    .select_for_update()
                    .filter(version=version,
                            manifest_version=result['manifest_version']).first())
        if existing is None:
            existing = VvlStructureManifest(version=version,
                                            manifest_version=result['manifest_version'])
        else:
            # Make sure no other current row remains before marking current.
            VvlStructureManifest.objects.filter(
                version=version, is_current=True).exclude(pk=existing.pk).update(
                    is_current=False)
        existing.canonical_hash = result['canonical_hash']
        existing.status = result['status']
        existing.page_count = result['page_count']
        existing.chapters = result['chapters']
        existing.diagnostics = result['diagnostics']
        existing.is_current = True
        existing.updated_at = timezone.now()
        existing.save()
    return result


def current_manifest(version: VvlDocumentVersion) -> VvlStructureManifest | None:
    manifest = (VvlStructureManifest.objects
                .filter(version=version, is_current=True)
                .order_by('-updated_at', '-pk').first())
    if manifest is None:
        return None
    if manifest.canonical_hash != (version.canonical_document_hash or ''):
        return None
    return manifest


def validate_scope_shape(scope, *, page_count: int | None = None):
    if scope is None:
        return {'kind': 'whole_document'}
    if not isinstance(scope, dict):
        raise StructureError('invalid_request', 'Scope must be an object.',
                             reason='invalid_scope')
    kind = scope.get('kind')
    if kind not in _SCOPE_KINDS:
        raise StructureError('invalid_request', 'Unknown scope kind.',
                             reason='unsupported_scope',
                             details={'field': 'scope.kind'})
    unknown = sorted(set(scope) - _SCOPE_KEYS[kind])
    if unknown:
        raise StructureError('invalid_request', 'Unknown scope field.',
                             reason='unknown_field',
                             details={'field': f'scope.{unknown[0]}'})
    if kind == 'whole_document':
        return {'kind': 'whole_document'}
    if kind == 'chapter':
        number = scope.get('chapter_number')
        if isinstance(number, bool) or not isinstance(number, int) or number < 1:
            raise StructureError('invalid_request',
                                 'chapter_number must be a positive integer.',
                                 reason='invalid_chapter',
                                 details={'field': 'scope.chapter_number'})
        return {'kind': 'chapter', 'chapter_number': number}
    if kind == 'section':
        sid = scope.get('section_id')
        if not isinstance(sid, str) or not sid.strip() or len(sid) > 256:
            raise StructureError('invalid_request',
                                 'section_id must be a non-empty string.',
                                 reason='invalid_section',
                                 details={'field': 'scope.section_id'})
        return {'kind': 'section', 'section_id': sid.strip()}
    page_from = scope.get('page_from')
    page_to = scope.get('page_to')
    for name, value in (('page_from', page_from), ('page_to', page_to)):
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise StructureError('invalid_request',
                                 f'{name} must be a positive integer.',
                                 reason='invalid_page_range',
                                 details={'field': f'scope.{name}'})
    if page_from > page_to:
        raise StructureError('invalid_request',
                             'page_from must not exceed page_to.',
                             reason='invalid_page_range')
    if page_count is not None and page_to > page_count:
        raise StructureError('invalid_request',
                             'page range exceeds document page count.',
                             reason='page_out_of_bounds',
                             details={'page_count': page_count})
    return {'kind': 'page_range', 'page_from': page_from, 'page_to': page_to}


def structure_unavailable(index: int, requested_scope, reason: str):
    return StructureError(
        'structure_unavailable',
        'Chapter-scoped access is unavailable because this document version '
        'does not have a validated chapter structure.',
        reason=reason or 'needs_reprocess',
        details={'index': index, 'requested_scope': requested_scope},
    )


def resolve_scope(version: VvlDocumentVersion, scope, *, index: int = 0,
                  purpose: str = 'selected_context') -> dict:
    """Return normalized hard bounds + bounded outline. Never document text."""
    manifest = current_manifest(version)
    page_count = manifest.page_count if manifest else None
    if page_count is None:
        from .catalogue import page_count_for
        page_count = page_count_for(version)
    scope = validate_scope_shape(scope, page_count=page_count)
    kind = scope['kind']

    if kind in ('chapter', 'section'):
        if manifest is None or manifest.status != VvlStructureManifest.Status.RELIABLE:
            raise structure_unavailable(
                index, scope,
                'needs_reprocess' if manifest and (
                    manifest.status == VvlStructureManifest.Status.NEEDS_REPROCESS)
                else 'structure_unreliable')
        chapters = manifest.chapters if isinstance(manifest.chapters, list) else []
        if kind == 'chapter':
            matches = [c for c in chapters
                       if c.get('chapter_number') == scope['chapter_number']]
            if not matches:
                raise structure_unavailable(index, scope, 'chapter_not_found')
            chapter = matches[0]
            normalized = {
                'kind': 'chapter',
                'chapter_numbers': [chapter['chapter_number']],
                'section_ids': list(chapter.get('section_ids') or []),
                'page_from': chapter['page_start'],
                'page_to': chapter['page_end'],
                'region_kinds': ['chapter'],
            }
            label = chapter.get('label') or f"Chapter {chapter['chapter_number']}"
        else:
            match = None
            for c in chapters:
                if scope['section_id'] in (c.get('section_ids') or []):
                    match = c
                    break
            if match is None:
                raise structure_unavailable(index, scope, 'section_not_found')
            normalized = {
                'kind': 'section',
                'chapter_numbers': [match['chapter_number']],
                'section_ids': [scope['section_id']],
                'page_from': match['page_start'],
                'page_to': match['page_end'],
                'region_kinds': ['chapter'],
            }
            label = match.get('label') or f"Chapter {match['chapter_number']}"
        outline = [{
            'chapter_number': c.get('chapter_number'),
            'label': c.get('label'),
            'page_start': c.get('page_start'),
            'page_end': c.get('page_end'),
            'section_ids': list(c.get('section_ids') or []),
        } for c in chapters if isinstance(c, dict)]
        return {
            'normalized_scope': normalized,
            'scope_label': label,
            'structure': {
                'status': manifest.status,
                'manifest_version': manifest.manifest_version,
                'page_count': manifest.page_count,
                'outline': outline,
            },
        }

    if kind == 'page_range':
        if page_count is None:
            raise structure_unavailable(index, scope, 'page_count_unavailable')
        normalized = {
            'kind': 'page_range',
            'chapter_numbers': [],
            'section_ids': [],
            'page_from': scope['page_from'],
            'page_to': scope['page_to'],
            'region_kinds': [],
        }
    else:
        normalized = {
            'kind': 'whole_document',
            'chapter_numbers': [],
            'section_ids': [],
            'page_from': 1 if page_count else None,
            'page_to': page_count,
            'region_kinds': [],
        }

    structure_status = (
        manifest.status if manifest is not None
        else VvlStructureManifest.Status.UNAVAILABLE
    )
    outline = []
    if manifest is not None and isinstance(manifest.chapters, list):
        outline = [{
            'chapter_number': c.get('chapter_number'),
            'label': c.get('label'),
            'page_start': c.get('page_start'),
            'page_end': c.get('page_end'),
            'section_ids': list(c.get('section_ids') or []),
        } for c in manifest.chapters if isinstance(c, dict)]
    return {
        'normalized_scope': normalized,
        'scope_label': 'Whole document' if kind == 'whole_document' else (
            f'Pages {scope["page_from"]}-{scope["page_to"]}'),
        'structure': {
            'status': structure_status,
            'manifest_version': manifest.manifest_version if manifest else None,
            'page_count': page_count,
            'outline': outline,
        },
    }
