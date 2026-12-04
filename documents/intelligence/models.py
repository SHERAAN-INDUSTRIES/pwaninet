"""
Document coverage manifests and versioned index lifecycle records (RAG-I01).

A ``DocumentCoverageManifest`` is the authoritative, versioned answer to
"did we actually index this document?" — one row per
``(document_version, index_version)``. It accounts for every expected page
with mutually exclusive outcomes and separately tracks extraction
completeness vs indexing completeness (RAG-R03 docs 05/18).

States follow the staged index lifecycle:
    staging → extracting → chunking → embedding → reconciling → validating
    → published (active) | complete_with_gaps | failed | superseded
"""

from django.db import models
from django.utils import timezone


class DocumentCoverageManifest(models.Model):
    """Versioned coverage + index-lifecycle record for a DocumentVersion."""

    STATE_CHOICES = [
        ('staging', 'Staging'),
        ('extracting', 'Extracting'),
        ('chunking', 'Chunking'),
        ('embedding', 'Embedding'),
        ('reconciling', 'Reconciling'),
        ('validating', 'Validating'),
        ('published', 'Published'),
        ('complete_with_gaps', 'Complete With Gaps'),
        ('failed', 'Failed'),
        ('superseded', 'Superseded'),
    ]

    document_version = models.ForeignKey(
        'documents.DocumentVersion',
        on_delete=models.CASCADE,
        related_name='coverage_manifests',
        help_text="Document version this manifest covers",
    )
    index_version = models.PositiveIntegerField(
        default=0,
        help_text="Index generation (0 = legacy/live index)",
    )

    # Pipeline identity
    pipeline_version = models.CharField(max_length=60, blank=True, default='')
    chunking_config_version = models.CharField(max_length=60, blank=True, default='')
    embedding_model = models.CharField(max_length=100, blank=True, default='')
    tokenizer_revision = models.CharField(max_length=120, blank=True, default='')

    # --- expected ---
    expected_pages = models.PositiveIntegerField(null=True, blank=True)
    expected_elements = models.PositiveIntegerField(null=True, blank=True)

    # --- extraction (mutually exclusive per-page outcomes) ---
    extracted_pages = models.PositiveIntegerField(default=0)
    blank_pages = models.JSONField(default=list, blank=True)
    scanned_pages = models.JSONField(default=list, blank=True)
    ocr_pages = models.JSONField(default=list, blank=True,
                                 help_text="[{page, engine, confidence, provenance}]")
    failed_pages = models.JSONField(default=list, blank=True,
                                    help_text="[{page, error}]")
    uncertain_regions = models.JSONField(default=list, blank=True,
                                         help_text="[{page, bbox?, reason}]")
    unsupported_regions = models.JSONField(default=list, blank=True,
                                           help_text="[{page, element_type, reason}]")
    extracted_elements = models.PositiveIntegerField(default=0)
    extraction_snapshot = models.JSONField(
        default=dict, blank=True,
        help_text="Bounded serialized extraction result (original content preserved independently of retrieval representations)",
    )

    # --- chunking ---
    expected_chunks = models.PositiveIntegerField(default=0)
    persisted_chunks = models.PositiveIntegerField(default=0)
    chunking_gaps = models.JSONField(default=list, blank=True)
    chunking_complete = models.BooleanField(default=False)

    # --- indexing (separate from extraction completeness) ---
    lexically_indexed_chunks = models.PositiveIntegerField(default=0)
    embedded_chunks = models.PositiveIntegerField(default=0)
    failed_embeddings = models.JSONField(default=list, blank=True,
                                         help_text="[{chunk_index, error}]")
    oversize_unsupported = models.PositiveIntegerField(default=0)
    indexing_complete = models.BooleanField(default=False)

    # --- lifecycle ---
    state = models.CharField(max_length=20, choices=STATE_CHOICES, default='staging', db_index=True)
    previous_index_version = models.PositiveIntegerField(null=True, blank=True)
    published_at = models.DateTimeField(null=True, blank=True)
    error = models.TextField(blank=True, default='')
    reconciliation = models.JSONField(default=dict, blank=True,
                                      help_text="Latest reconciliation check results")

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Document Coverage Manifest"
        verbose_name_plural = "Document Coverage Manifests"
        constraints = [
            models.UniqueConstraint(
                fields=['document_version', 'index_version'],
                name='documents_manifest_version_uniq',
            ),
        ]
        indexes = [
            models.Index(fields=['document_version', 'state']),
            models.Index(fields=['state', 'updated_at']),
        ]

    def __str__(self):
        return (f"Manifest v{self.document_version_id}/idx{self.index_version} "
                f"({self.state})")

    # -- helpers ---------------------------------------------------------
    @property
    def is_published(self) -> bool:
        return self.state == 'published' and self.published_at is not None

    def mark_state(self, state: str, **fields) -> None:
        self.state = state
        for key, value in fields.items():
            setattr(self, key, value)
        self.save()

    def publish(self, previous_index_version=None) -> None:
        self.state = 'published'
        self.published_at = timezone.now()
        self.previous_index_version = previous_index_version
        self.save(update_fields=[
            'state', 'published_at', 'previous_index_version', 'updated_at',
        ])
