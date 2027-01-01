"""VVL domain models — independent foundation (Phase 1).

Implements the entity inventory from
``VVL Documentation/05-Foundation-and-Contracts/architecture/02-domain-model-proposal.md``.
No FK to legacy ``documents``/``pwanimate`` models. The only cross-app
reference is ``settings.AUTH_USER_MODEL`` for ownership/grants — an
identity reference, not a document dependency.
"""

from django.conf import settings
from django.db import models


class VvlDocument(models.Model):
    """Stable canonical document identity across versions."""

    class LifecycleStatus(models.TextChoices):
        DRAFT = 'draft', 'Draft'
        PROCESSING = 'processing', 'Processing'
        READY = 'ready', 'Ready'
        RESTRICTED = 'restricted', 'Restricted'
        ARCHIVED = 'archived', 'Archived'
        DELETED = 'deleted', 'Deleted'

    class ModerationState(models.TextChoices):
        UNREVIEWED = 'unreviewed', 'Unreviewed'
        # WP-F2.7: explicit publication-review states. Submission never
        # flips visibility — a document only becomes public through the
        # approve → publish moderator path.
        PENDING_REVIEW = 'pending_review', 'Pending review'
        APPROVED = 'approved', 'Approved'
        REJECTED = 'rejected', 'Rejected'
        QUARANTINED = 'quarantined', 'Quarantined'
        REMOVED = 'removed', 'Removed'

    title = models.CharField(max_length=512)
    slug = models.SlugField(max_length=255, blank=True)
    # Contract §1 share_ref: raw UUID, no namespace prefix. Possession of
    # this value is the unlisted-visibility read credential (security/01 §1).
    share_ref = models.UUIDField(null=True, blank=True, unique=True)
    language = models.CharField(max_length=16, blank=True, default='')
    kind = models.CharField(max_length=64, blank=True, default='')
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
        related_name='vvl_documents', null=True, blank=True)
    visibility = models.CharField(
        max_length=16, default='private',
        choices=[('public', 'Public'), ('unlisted', 'Unlisted'),
                 ('restricted', 'Restricted'), ('private', 'Private')])
    status = models.CharField(
        max_length=16, choices=LifecycleStatus.choices,
        default=LifecycleStatus.DRAFT, db_index=True)
    moderation_state = models.CharField(
        max_length=16, choices=ModerationState.choices,
        default=ModerationState.UNREVIEWED)
    current_version = models.ForeignKey(
        'VvlDocumentVersion', on_delete=models.SET_NULL,
        null=True, blank=True, related_name='+')
    metadata = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [models.Index(fields=['status', 'visibility'])]

    def __str__(self):
        return f'{self.title} ({self.pk})'


class VvlDocumentVersion(models.Model):
    """Immutable version snapshot. Canonical content never mutates in place."""

    class Status(models.TextChoices):
        PENDING = 'pending', 'Pending'
        PROCESSING = 'processing', 'Processing'
        READY = 'ready', 'Ready'
        FAILED = 'failed', 'Failed'
        SUPERSEDED = 'superseded', 'Superseded'
        REVOKED = 'revoked', 'Revoked'
        UNPUBLISHED = 'unpublished', 'Unpublished'
        DELETED = 'deleted', 'Deleted'

    document = models.ForeignKey(
        VvlDocument, on_delete=models.CASCADE, related_name='versions')
    version_number = models.PositiveIntegerField()
    source_files_hash = models.CharField(max_length=71)
    canonical_document_hash = models.CharField(max_length=71, blank=True, default='')
    processing_version = models.CharField(max_length=64, blank=True, default='')
    schema_version = models.CharField(max_length=32, default='vvl-canonical/1.0')
    status = models.CharField(
        max_length=16, choices=Status.choices,
        default=Status.PENDING, db_index=True)
    spark_eligible = models.BooleanField(
        default=True,
        help_text='Machine-readable predicate for the service-scoped indexer (ADR-015)')
    metadata_revision = models.PositiveIntegerField(default=0)
    change_notes = models.TextField(blank=True, default='')
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL,
        null=True, blank=True, related_name='+')
    published_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=['document', 'version_number'],
                name='vvl_unique_doc_version_number'),
        ]
        indexes = [models.Index(fields=['document', 'status'])]

    def __str__(self):
        return f'{self.document_id} v{self.version_number}'


class VvlOriginalFile(models.Model):
    """Uploaded original binary/binaries for a version."""

    version = models.ForeignKey(
        VvlDocumentVersion, on_delete=models.CASCADE, related_name='original_files')
    ordinal = models.PositiveIntegerField(default=0)
    original_filename = models.CharField(max_length=512)
    mime_type = models.CharField(max_length=128)
    size_bytes = models.BigIntegerField(default=0)
    checksum = models.CharField(max_length=71)
    storage_key = models.CharField(max_length=1024)
    page_count = models.PositiveIntegerField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=['version', 'ordinal'], name='vvl_unique_version_file_ordinal'),
        ]


class VvlDerivedArtifact(models.Model):
    """Produced artifacts: page images, thumbnails, canonical exports, etc."""

    class Kind(models.TextChoices):
        PAGE_IMAGE = 'page_image', 'Page image'
        THUMBNAIL = 'thumbnail', 'Thumbnail'
        PREVIEW = 'preview', 'Preview'
        EXTRACTED_TEXT = 'extracted_text', 'Extracted text'
        CANONICAL_JSON = 'canonical_json', 'Canonical JSON export'
        COVERAGE_REPORT = 'coverage_report', 'Coverage report'
        OTHER = 'other', 'Other'

    version = models.ForeignKey(
        VvlDocumentVersion, on_delete=models.CASCADE, related_name='artifacts')
    kind = models.CharField(max_length=32, choices=Kind.choices)
    storage_key = models.CharField(max_length=1024)
    mime_type = models.CharField(max_length=128, blank=True, default='')
    size_bytes = models.BigIntegerField(default=0)
    checksum = models.CharField(max_length=71, blank=True, default='')
    produced_by_stage = models.CharField(max_length=64, blank=True, default='')
    metadata = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)


class VvlProcessingRun(models.Model):
    """One attempt to take a version from pending to terminal state."""

    class Status(models.TextChoices):
        PENDING = 'pending', 'Pending'
        RUNNING = 'running', 'Running'
        SUCCEEDED = 'succeeded', 'Succeeded'
        FAILED = 'failed', 'Failed'
        CANCELLED = 'cancelled', 'Cancelled'

    version = models.ForeignKey(
        VvlDocumentVersion, on_delete=models.CASCADE, related_name='processing_runs')
    pipeline_version = models.CharField(max_length=64)
    idempotency_key = models.CharField(max_length=128, unique=True)
    status = models.CharField(
        max_length=16, choices=Status.choices, default=Status.PENDING, db_index=True)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    error = models.TextField(blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)


class VvlProcessingStageRun(models.Model):
    """One stage within a run."""

    class Status(models.TextChoices):
        PENDING = 'pending', 'Pending'
        RUNNING = 'running', 'Running'
        SUCCEEDED = 'succeeded', 'Succeeded'
        FAILED = 'failed', 'Failed'
        SKIPPED = 'skipped', 'Skipped'

    run = models.ForeignKey(
        VvlProcessingRun, on_delete=models.CASCADE, related_name='stage_runs')
    stage = models.CharField(max_length=32)
    status = models.CharField(
        max_length=16, choices=Status.choices, default=Status.PENDING)
    attempt_count = models.PositiveIntegerField(default=0)
    adapter = models.CharField(max_length=128, blank=True, default='')
    error = models.TextField(blank=True, default='')
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['run', 'stage'], name='vvl_unique_run_stage'),
        ]


class VvlProcessingCheckpoint(models.Model):
    """Resumable per-stage state."""

    stage_run = models.ForeignKey(
        VvlProcessingStageRun, on_delete=models.CASCADE, related_name='checkpoints')
    cursor = models.CharField(max_length=255, blank=True, default='')
    artifact_refs = models.JSONField(default=list, blank=True)
    payload_hash = models.CharField(max_length=71, blank=True, default='')
    payload = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)


class VvlCanonicalDocument(models.Model):
    """Canonical JSON per (version, schema_version). Immutable rows."""

    version = models.ForeignKey(
        VvlDocumentVersion, on_delete=models.CASCADE, related_name='canonical_documents')
    schema_version = models.CharField(max_length=32, default='vvl-canonical/1.0')
    canonical_json = models.JSONField()
    canonical_document_hash = models.CharField(max_length=71)
    search_vector = models.TextField(blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=['version', 'schema_version'], name='vvl_unique_version_schema'),
        ]


class VvlAccessGrant(models.Model):
    """Explicit exception grants on top of computed VvlAccessPolicy."""

    class SubjectKind(models.TextChoices):
        USER = 'user', 'User'
        GROUP = 'group', 'Group'
        INSTITUTION = 'institution', 'Institution'

    class Permission(models.TextChoices):
        READ = 'read', 'Read'
        WRITE = 'write', 'Write'
        ADMIN = 'admin', 'Admin'
        # WP-F2.4: delivery/download is an independent axis — a read-only
        # grant must never imply download, and a download grant must not
        # imply inline read.
        DOWNLOAD = 'download', 'Download'

    document = models.ForeignKey(
        VvlDocument, on_delete=models.CASCADE, related_name='access_grants')
    version = models.ForeignKey(
        VvlDocumentVersion, on_delete=models.CASCADE,
        null=True, blank=True, related_name='access_grants',
        help_text='Null = applies to all versions')
    # 'institution' grants are stored but never match in VvlAccessPolicy —
    # institutional entitlement requires the Phase-5 taxonomy and VVL must
    # not import legacy models to resolve them (security/01 §2).
    subject_kind = models.CharField(max_length=16, choices=SubjectKind.choices)
    subject_id = models.BigIntegerField()
    permission = models.CharField(max_length=8, choices=Permission.choices)
    granted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL,
        null=True, blank=True, related_name='+')
    expires_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [models.Index(fields=['document', 'subject_kind', 'subject_id'])]


class VvlAliasMapping(models.Model):
    """Permanent, immutable alias resolution (D-PROV-1a).

    Legacy ``doc:vasto.*``/``docver:vasto.*`` IDs resolve to canonical
    ``doc:vvl.*``/``docver:vvl.*`` IDs. Rows are never updated or deleted
    by application code; collisions are fatal at write time.
    """

    class AliasKind(models.TextChoices):
        LEGACY_DOCUMENT_ID = 'legacy_document_id', 'Legacy document ID'
        LEGACY_VERSION_ID = 'legacy_version_id', 'Legacy version ID'
        LEGACY_SHARE_ID = 'legacy_share_id', 'Legacy share ID'

    alias_kind = models.CharField(max_length=32, choices=AliasKind.choices)
    alias_value = models.CharField(max_length=255)
    document = models.ForeignKey(
        VvlDocument, on_delete=models.PROTECT, related_name='aliases')
    version = models.ForeignKey(
        VvlDocumentVersion, on_delete=models.PROTECT,
        null=True, blank=True, related_name='aliases',
        help_text='Required for version/share aliases; null for document aliases')
    audit_note = models.TextField(blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=['alias_kind', 'alias_value'], name='vvl_unique_alias'),
        ]


class VvlOutboxEvent(models.Model):
    """Transactional outbox row; drained to Redis Streams by lane."""

    class Lane(models.TextChoices):
        CONTENT = 'content', 'Content'
        CONTROL = 'control', 'Control'

    class Status(models.TextChoices):
        PENDING = 'pending', 'Pending'
        PUBLISHED = 'published', 'Published'
        FAILED = 'failed', 'Failed'

    event_id = models.CharField(max_length=64, unique=True)
    event_type = models.CharField(max_length=64, db_index=True)
    schema_version = models.CharField(max_length=32, default='vvl-events/1.0')
    aggregate_document_id = models.CharField(max_length=64)
    aggregate_version_id = models.CharField(max_length=64)
    payload = models.JSONField()
    lane = models.CharField(max_length=8, choices=Lane.choices, db_index=True)
    occurred_at = models.DateTimeField()
    status = models.CharField(
        max_length=16, choices=Status.choices,
        default=Status.PENDING, db_index=True)
    published_at = models.DateTimeField(null=True, blank=True)
    attempts = models.PositiveIntegerField(default=0)
    last_error = models.TextField(blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['id']
        indexes = [models.Index(fields=['lane', 'status', 'id'])]


class VvlSparkIngestionState(models.Model):
    """VVL's source of truth for Spark ingestion per (version, idxver)."""

    class AckStatus(models.TextChoices):
        ANNOUNCED = 'announced', 'Announced'
        ACKED = 'acked', 'Acked'
        FAILED = 'failed', 'Failed'
        PARTIAL = 'partial', 'Partial'
        GONE = 'gone', 'Gone'

    version = models.ForeignKey(
        VvlDocumentVersion, on_delete=models.CASCADE,
        related_name='spark_ingestion_states')
    index_version_id = models.CharField(max_length=128, blank=True, default='')
    announced_hash = models.CharField(max_length=71, blank=True, default='')
    ack_status = models.CharField(
        max_length=16, choices=AckStatus.choices,
        default=AckStatus.ANNOUNCED)
    indexed_diagnostics = models.JSONField(default=dict, blank=True)
    last_error = models.TextField(blank=True, default='')
    attempt_count = models.PositiveIntegerField(default=0)
    announced_at = models.DateTimeField(null=True, blank=True)
    acked_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=['version', 'index_version_id'],
                name='vvl_unique_version_idxver'),
        ]


class VvlModerationRecord(models.Model):
    """Immutable moderation history."""

    document = models.ForeignKey(
        VvlDocument, on_delete=models.CASCADE, related_name='moderation_records')
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL,
        null=True, blank=True, related_name='+')
    action = models.CharField(max_length=32)
    reason = models.TextField(blank=True, default='')
    metadata = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)


class VvlMetadataAssertion(models.Model):
    """Candidate metadata value with provenance + verification state.

    AI/heuristic-extracted values are stored UNVERIFIED and must never be
    treated as authoritative institutional data without a separate
    verification step (Phase-2 classification foundation).
    """

    class VerificationStatus(models.TextChoices):
        UNVERIFIED = 'unverified', 'Unverified'
        VERIFIED = 'verified', 'Verified'
        REJECTED = 'rejected', 'Rejected'

    document = models.ForeignKey(
        VvlDocument, on_delete=models.CASCADE,
        related_name='metadata_assertions')
    version = models.ForeignKey(
        VvlDocumentVersion, on_delete=models.CASCADE,
        related_name='metadata_assertions')
    field = models.CharField(max_length=64, db_index=True)
    value = models.TextField()
    source = models.CharField(max_length=64, blank=True, default='')
    confidence = models.FloatField(null=True, blank=True)
    verification_status = models.CharField(
        max_length=16, choices=VerificationStatus.choices,
        default=VerificationStatus.UNVERIFIED, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)


class VvlDocumentCatalogueMetadata(models.Model):
    """Authoritative catalogue projection (M1).

    Only declared or verified values are promoted; unknown is honest.
    """

    class MaterialType(models.TextChoices):
        BOOK = 'book', 'Book'
        TEXTBOOK = 'textbook', 'Textbook'
        PAST_PAPER = 'past_paper', 'Past paper'
        NOTES = 'notes', 'Notes'
        PAPER = 'paper', 'Paper'
        PROBLEM_SET = 'problem_set', 'Problem set'
        SYLLABUS = 'syllabus', 'Syllabus'
        REFERENCE = 'reference', 'Reference'
        SLIDES = 'slides', 'Slides'
        ASSIGNMENT = 'assignment', 'Assignment'
        EXAM = 'exam', 'Exam'
        CAT = 'cat', 'CAT'
        OTHER = 'other', 'Other'
        UNKNOWN = 'unknown', 'Unknown'

    class Source(models.TextChoices):
        DECLARED = 'declared', 'Declared'
        VERIFIED_ASSERTION = 'verified_assertion', 'Verified assertion'
        BACKFILL = 'backfill', 'Backfill'
        UNKNOWN = 'unknown', 'Unknown'

    document = models.OneToOneField(
        VvlDocument, on_delete=models.CASCADE,
        related_name='catalogue_metadata')
    material_type = models.CharField(
        max_length=32, choices=MaterialType.choices,
        default=MaterialType.UNKNOWN, db_index=True)
    category = models.CharField(max_length=128, blank=True, default='', db_index=True)
    author = models.CharField(max_length=512, blank=True, default='', db_index=True)
    institution = models.CharField(max_length=256, blank=True, default='', db_index=True)
    language = models.CharField(max_length=16, blank=True, default='', db_index=True)
    search_text = models.TextField(blank=True, default='')
    raw_material_type = models.CharField(max_length=64, blank=True, default='')
    metadata_source = models.CharField(
        max_length=32, choices=Source.choices,
        default=Source.UNKNOWN, db_index=True)
    normalization_version = models.CharField(max_length=32, default='catalogue-v1')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [
            models.Index(fields=['material_type', 'category'],
                         name='vvl_cat_type_cat_idx'),
        ]


class VvlStructureManifest(models.Model):
    """Validated per-version structural manifest. Only reliable manifests
    permit chapter/section scope."""

    class Status(models.TextChoices):
        RELIABLE = 'reliable', 'Reliable'
        PARTIAL = 'partial', 'Partial'
        NEEDS_REPROCESS = 'needs_reprocess', 'Needs reprocess'
        UNVERIFIED = 'unverified', 'Unverified'
        UNAVAILABLE = 'unavailable', 'Unavailable'

    version = models.ForeignKey(
        VvlDocumentVersion, on_delete=models.CASCADE,
        related_name='structure_manifests')
    manifest_version = models.CharField(max_length=32, default='structure-v1')
    canonical_hash = models.CharField(max_length=71, blank=True, default='')
    status = models.CharField(
        max_length=24, choices=Status.choices, db_index=True,
        default=Status.UNAVAILABLE)
    page_count = models.PositiveIntegerField(null=True, blank=True)
    chapters = models.JSONField(default=list, blank=True)
    diagnostics = models.JSONField(default=dict, blank=True)
    is_current = models.BooleanField(default=True, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=['version', 'manifest_version'],
                name='vvl_unique_version_manifest_version'),
            models.UniqueConstraint(
                fields=['version'],
                condition=models.Q(is_current=True),
                name='vvl_unique_current_manifest_per_version'),
        ]
        indexes = [
            models.Index(fields=['version', 'is_current'],
                         name='vvl_manifest_ver_current_idx'),
        ]
