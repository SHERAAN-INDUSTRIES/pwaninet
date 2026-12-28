"""VVL domain services — Phase-1 foundation operations.

These are the only write paths for document lifecycle events; they keep
hash computation, storage, canonical persistence and outbox emission in
one transaction so events can never drift from state.
"""

from django.db import transaction
from django.utils import timezone

from . import events, hashing, storage
from .models import (VvlCanonicalDocument, VvlDocument, VvlDocumentVersion,
                     VvlOriginalFile)


def create_document(*, title: str, owner=None, visibility='private',
                    kind='', language='', created_by=None) -> VvlDocument:
    import uuid
    return VvlDocument.objects.create(
        title=title, owner=owner, visibility=visibility,
        kind=kind, language=language,
        # Contract §1: share_ref is a raw UUID (no prefix); every document
        # gets one at creation so unlisted sharing and documents.resolve
        # by=share_ref work for native VVL documents.
        share_ref=uuid.uuid4())


def create_version(document: VvlDocument, *, files, created_by=None,
                   change_notes='') -> VvlDocumentVersion:
    """Create a pending version from uploaded file objects.

    ``files``: iterable of file-like objects with ``.name`` and readable
    bytes. Buffers content (Phase-1 sizes are modest; streaming ingest is
    a Phase-2 concern), computes checksums, persists originals under
    ``vvl/<doc>/<ver>/original/…`` keys, creates the version row, and marks
    the document processing.
    """
    import io

    backend = storage.get_storage()
    blobs = [(getattr(f, 'name', 'upload.bin') or 'upload.bin', f.read())
             for f in files]
    checksums = []
    for _, data in blobs:
        checksum, _ = storage.checksum_fileobj(io.BytesIO(data))
        checksums.append(checksum)
    sfh = hashing.source_files_hash(checksums)

    with transaction.atomic():
        last = (VvlDocumentVersion.objects
                .filter(document=document)
                .order_by('-version_number').first())
        version = VvlDocumentVersion.objects.create(
            document=document,
            version_number=(last.version_number + 1) if last else 1,
            source_files_hash=sfh,
            created_by=created_by or document.owner,
            change_notes=change_notes,
        )
        for ordinal, (name, data) in enumerate(blobs):
            checksum, size = storage.checksum_fileobj(io.BytesIO(data))
            key = storage.storage_key(
                document.pk, version.pk, 'original', f'{ordinal}-{name}')
            backend.save(key, io.BytesIO(data))
            VvlOriginalFile.objects.create(
                version=version, ordinal=ordinal,
                original_filename=name[:512],
                mime_type='application/octet-stream',
                size_bytes=size, checksum=checksum, storage_key=key)
        document.status = VvlDocument.LifecycleStatus.PROCESSING
        document.save(update_fields=['status', 'updated_at'])
        # Durable trigger: once the version + originals commit, kick off
        # the processing pipeline. on_commit guarantees the run is only
        # created for a fully persisted version, and start_processing is
        # idempotent so duplicate calls collapse to one active run.
        transaction.on_commit(
            lambda: _auto_start_processing(version.pk))
    return version


def _auto_start_processing(version_id: int):
    """Post-commit hook: enqueue pipeline processing for a new version.

    Runs outside the create_version transaction; failures are logged,
    never raised into the upload path — a missed enqueue leaves a
    PENDING run that ``sweep_stuck_runs`` recovers.
    """
    import logging
    log = logging.getLogger('vvl.services')
    try:
        version = VvlDocumentVersion.objects.get(pk=version_id)
        if version.status == VvlDocumentVersion.Status.DELETED:
            return
        from . import processing
        processing.start_processing(version)
    except Exception:  # noqa: BLE001 — never break the write path
        log.exception('vvl auto-processing start failed version=%s',
                      version_id)


def store_canonical(version: VvlDocumentVersion, canonical_doc: dict) -> VvlCanonicalDocument:
    """Validate + persist canonical JSON; hash must match document block.

    Enforces BOTH the JSON Schema and the normative rules from
    document-schema/01 §10 (``check_normative_rules``) — invalid canonical
    content can never be persisted as a valid canonical version (F-06).
    """
    from .canonical import assert_canonical, check_normative_rules
    assert_canonical(canonical_doc)
    violations = check_normative_rules(canonical_doc)
    if violations:
        raise ValueError(
            'canonical document failed normative rules: '
            + '; '.join(violations[:10]))
    computed = hashing.canonical_document_hash(canonical_doc)
    declared = (canonical_doc.get('document') or {}).get('canonical_document_hash')
    if declared and declared != computed:
        raise ValueError('canonical_document_hash mismatch')
    row = VvlCanonicalDocument.objects.create(
        version=version,
        schema_version=canonical_doc.get('schema', 'vvl-canonical/1.0'),
        canonical_json=canonical_doc,
        canonical_document_hash=computed,
    )
    if not version.canonical_document_hash:
        version.canonical_document_hash = computed
        version.save(update_fields=['canonical_document_hash'])
    return row


def mark_ready(version: VvlDocumentVersion) -> VvlDocumentVersion:
    """Transition version to ready and emit document.version.ready.

    Caller is responsible for having stored canonical content first.
    Creates the ``ANNOUNCED`` ``VvlSparkIngestionState`` row required by
    contract §5.1 *before* the outbox event, inside the same transaction,
    so "announced but unacked" is always representable.
    """
    from .models import VvlSparkIngestionState
    with transaction.atomic():
        version.status = VvlDocumentVersion.Status.READY
        version.published_at = timezone.now()
        version.save(update_fields=['status', 'published_at'])
        doc = version.document
        if doc.current_version_id != version.pk:
            doc.current_version = version
            doc.status = VvlDocument.LifecycleStatus.READY
            doc.save(update_fields=['current_version', 'status', 'updated_at'])
        VvlSparkIngestionState.objects.get_or_create(
            version=version, index_version_id='',
            defaults={
                'ack_status': VvlSparkIngestionState.AckStatus.ANNOUNCED,
                'announced_hash': version.canonical_document_hash,
                'announced_at': timezone.now(),
            })
        events.emit('document.version.ready', version,
                    events.ready_payload(version))
    return version


def emit_metadata_changed(version: VvlDocumentVersion):
    with transaction.atomic():
        version.metadata_revision += 1
        version.save(update_fields=['metadata_revision'])
        events.emit('document.version.metadata_changed', version,
                    events.ready_payload(version))


def emit_access_changed(version: VvlDocumentVersion):
    with transaction.atomic():
        events.emit('document.version.access_changed', version,
                    events.access_changed_payload(version))


def emit_unpublished(version: VvlDocumentVersion, reason=''):
    with transaction.atomic():
        version.status = VvlDocumentVersion.Status.UNPUBLISHED
        version.save(update_fields=['status'])
        events.emit('document.version.unpublished', version,
                    {'reason': reason,
                     'canonical_document_hash': version.canonical_document_hash})


def emit_deleted(version: VvlDocumentVersion):
    """Tombstone event — IDs/hashes only; content may already be gone."""
    with transaction.atomic():
        version.status = VvlDocumentVersion.Status.DELETED
        version.save(update_fields=['status'])
        version.document.status = VvlDocument.LifecycleStatus.DELETED
        version.document.save(update_fields=['status', 'updated_at'])
        events.emit('document.version.deleted', version,
                    events.deleted_payload(version))


def emit_failed(version: VvlDocumentVersion, *, stage, error_code,
                retryable=False):
    payload = {
        'version_number': version.version_number,
        'stage': stage,
        'error_code': error_code,
        'retryable': retryable,
        'canonical_document_hash': version.canonical_document_hash or None,
    }
    with transaction.atomic():
        events.emit('document.version.failed', version, payload)
