"""Pwanimate Domain Models.

Phase 2C: MVP DocumentChunk Persistence.
Establishes a reliable, version-aware database representation for
structured document chunks produced by extraction and chunking pipelines.
"""

import hashlib
import uuid
from django.conf import settings
from django.db import models
from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.utils import timezone
from pgvector.django import VectorField
from django.contrib.postgres.search import SearchVector, SearchVectorField
from django.contrib.postgres.indexes import GinIndex


class DocumentChunk(models.Model):
    """
    Represents an atomic, ordered, version-aware structural chunk of a document.

    Each chunk belongs authoritatively to a specific DocumentVersion and inherits
    its relationship to the root Document. Chunks preserve structural provenance
    (page numbers, slide numbers, section headings, element types) without duplicating
    the full academic hierarchy, keeping retrieval grounded and citation-ready.

    RAG-I01: ``index_version`` scopes the deterministic ordering namespace so a
    staged replacement index can coexist with the live one (0 = legacy/live).
    """

    CHUNK_TYPE_CHOICES = [
        ('heading', 'Heading'),
        ('paragraph', 'Paragraph'),
        ('table', 'Table'),
        ('slide', 'Slide'),
        ('notes', 'Notes'),
        ('code', 'Code'),
        ('text', 'Text'),
        # RAG-I01 additive types
        ('list', 'List'),
        ('equation', 'Equation'),
        ('figure', 'Figure'),
        ('caption', 'Caption'),
        ('unknown', 'Unknown / Unsupported'),
        ('unsupported', 'Unsupported Oversize'),
    ]

    EMBEDDING_STATUS_CHOICES = [
        ('pending', 'Pending'),
        ('processing', 'Processing'),
        ('completed', 'Completed'),
        ('failed', 'Failed'),
    ]

    # Identity & Relationships
    id = models.BigAutoField(primary_key=True)
    document = models.ForeignKey(
        'documents.Document',
        on_delete=models.CASCADE,
        related_name='chunks',
        help_text="Source document"
    )
    document_version = models.ForeignKey(
        'documents.DocumentVersion',
        on_delete=models.CASCADE,
        related_name='chunks',
        help_text="Specific document version that produced this chunk"
    )

    # Deterministic Ordering
    chunk_index = models.PositiveIntegerField(
        validators=[MinValueValidator(0)],
        help_text="Zero-based sequence index within the document version + index version"
    )
    index_version = models.PositiveIntegerField(
        default=0,
        db_index=True,
        help_text="Index generation this chunk belongs to (0 = legacy/live index)"
    )

    # Lexical search vector (RAG-I01): DB-generated tsvector over the exact
    # stored content. Independent of vector embeddings; never alters ranking.
    search_vector = models.GeneratedField(
        expression=SearchVector('content', config='english'),
        output_field=SearchVectorField(null=True),
        db_persist=True,
        help_text="Generated PostgreSQL tsvector for lexical retrieval",
    )

    # Content & Integrity
    content = models.TextField(
        help_text="Extracted text content of the chunk"
    )
    content_hash = models.CharField(
        max_length=64,
        db_index=True,
        help_text="SHA-256 hash of content for change and duplicate detection"
    )

    # Structural Provenance
    chunk_type = models.CharField(
        max_length=30,
        choices=CHUNK_TYPE_CHOICES,
        default='paragraph',
        db_index=True,
        help_text="Semantic structural element type"
    )
    page_number = models.PositiveIntegerField(
        null=True,
        blank=True,
        db_index=True,
        help_text="Starting page number (1-indexed, for paginated formats like PDF)"
    )
    page_end = models.PositiveIntegerField(
        null=True,
        blank=True,
        help_text="Ending page number if chunk spans multiple pages"
    )
    slide_number = models.PositiveIntegerField(
        null=True,
        blank=True,
        db_index=True,
        help_text="Slide number (1-indexed, for presentations like PPTX)"
    )
    section_heading = models.CharField(
        max_length=300,
        blank=True,
        default='',
        help_text="Active section or chapter heading context"
    )
    metadata = models.JSONField(
        default=dict,
        blank=True,
        help_text="Additional location provenance (bbox coordinates, table row count, notes flags)"
    )

    # Lifecycle State
    is_active = models.BooleanField(
        default=False,
        db_index=True,
        help_text="Whether this chunk is active and eligible for retrieval"
    )

    # Embedding Metadata & Vector Storage (Phase 2F)
    embedding = VectorField(
        dimensions=768,
        null=True,
        blank=True,
        help_text="Vector embedding of chunk content (768 dimensions for text-embedding-004)"
    )
    embedding_status = models.CharField(
        max_length=20,
        choices=EMBEDDING_STATUS_CHOICES,
        default='pending',
        db_index=True,
        help_text="Lifecycle status of vector embedding generation"
    )
    embedding_model = models.CharField(
        max_length=100,
        blank=True,
        default='',
        help_text="Model identifier used to produce vector embeddings"
    )

    # Timestamps
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['document_version', 'chunk_index']
        verbose_name = "Document Chunk"
        verbose_name_plural = "Document Chunks"
        constraints = [
            models.UniqueConstraint(
                fields=['document_version', 'index_version', 'chunk_index'],
                name='pwanimate_chunk_version_index_uniq'
            ),
            models.CheckConstraint(
                condition=models.Q(chunk_index__gte=0),
                name='pwanimate_chunk_index_non_negative'
            ),
            models.CheckConstraint(
                condition=~models.Q(content=''),
                name='pwanimate_chunk_content_not_empty'
            ),
        ]
        indexes = [
            models.Index(fields=['document_version', 'chunk_index']),
            models.Index(fields=['document_version', 'index_version', 'is_active']),
            models.Index(fields=['document', 'is_active']),
            GinIndex(fields=['search_vector'], name='docchunk_sv_gin'),
            models.Index(fields=['page_number']),
            models.Index(fields=['slide_number']),
        ]

    def __str__(self):
        return f"{self.document.title} [v{self.document_version.version_number}:{self.chunk_index}]"

    def clean(self):
        super().clean()
        if self.document_version_id and self.document_id:
            if self.document_id != self.document_version.document_id:
                raise ValidationError({
                    'document_version': 'Document version must belong to the referenced document.'
                })

    def save(self, *args, **kwargs):
        # Auto-fill document from document_version if omitted
        if self.document_version_id and not self.document_id:
            self.document_id = self.document_version.document_id

        # Auto-compute SHA-256 content hash if not set
        if not self.content_hash and self.content:
            self.content_hash = hashlib.sha256(self.content.encode('utf-8')).hexdigest()

        self.clean()
        super().save(*args, **kwargs)

    @property
    def char_count(self) -> int:
        """Character count of chunk content."""
        return len(self.content) if self.content else 0

    def activate(self):
        """Activate chunk for retrieval."""
        self.is_active = True
        self.save(update_fields=['is_active', 'updated_at'])

    def deactivate(self):
        """Deactivate chunk from retrieval."""
        self.is_active = False
        self.save(update_fields=['is_active', 'updated_at'])


class PwanimateConversation(models.Model):
    """
    Persistent conversational thread between an authenticated student and Pwanimate.
    """
    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False,
    )
    canonical_study_session = models.ForeignKey('PwanimateStudySession', null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    study_binding_generation = models.PositiveIntegerField(default=0)

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="pwanimate_conversations",
        db_index=True,
    )
    title = models.CharField(
        max_length=255,
        blank=True,
    )
    created_at = models.DateTimeField(
        auto_now_add=True,
        db_index=True,
    )
    updated_at = models.DateTimeField(
        auto_now=True,
        db_index=True,
    )
    # Personalized empty-state summary (see pwanimate.services.empty_state).
    topic = models.CharField(
        max_length=120,
        blank=True,
        default="",
        help_text="Short subject label for the empty-state headline (1-4 words)",
    )
    gist = models.CharField(
        max_length=200,
        blank=True,
        default="",
        help_text="Phrase that reads naturally after 'You were' in the empty-state subline",
    )
    suggestions = models.JSONField(
        default=list,
        blank=True,
        help_text="2-3 first-person follow-up actions for the empty-state suggestion list",
    )
    resumable = models.BooleanField(
        default=False,
        db_index=True,
        help_text="Whether this chat is worth offering as a 'continue' candidate",
    )
    summarized_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="When the empty-state summary fields were last generated",
    )
    summary_version = models.PositiveIntegerField(
        default=0,
        help_text="Empty-state summary schema/prompt version that produced the stored fields",
    )

    class Meta:
        ordering = ["-updated_at"]
        indexes = [
            models.Index(fields=["user", "-updated_at"]),
        ]

    def __str__(self):
        return f"{self.title or 'Conversation'} ({self.id})"


class PwanimateMessage(models.Model):
    """
    Individual conversational turn within a Pwanimate conversation.
    """
    ROLE_CHOICES = [
        ("user", "User"),
        ("assistant", "Assistant"),
    ]

    id = models.BigAutoField(primary_key=True)
    conversation = models.ForeignKey(
        PwanimateConversation,
        on_delete=models.CASCADE,
        related_name="messages",
        db_index=True,
    )
    role = models.CharField(
        max_length=20,
        choices=ROLE_CHOICES,
        db_index=True,
    )
    content = models.TextField()
    activity = models.JSONField(default=list, blank=True)
    citations = models.JSONField(
        default=list,
        blank=True,
    )
    sources = models.JSONField(
        default=list,
        blank=True,
    )
    # Which model actually served this turn, and what it cost.
    #
    # `UsageRecord` holds the billing ledger, but the answer itself did not
    # record who produced it, so answers could not be joined to models for
    # evaluation. Without this there is no way to answer "is the new model
    # better?" -- which is the question every fine-tune has to answer first.
    provider = models.CharField(
        max_length=32,
        blank=True,
        default="",
        db_index=True,
    )
    model_id = models.CharField(
        max_length=160,
        blank=True,
        default="",
        db_index=True,
    )
    task = models.CharField(
        max_length=64,
        blank=True,
        default="",
        db_index=True,
    )
    prompt_tokens = models.PositiveIntegerField(default=0)
    completion_tokens = models.PositiveIntegerField(default=0)
    total_tokens = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(
        auto_now_add=True,
        db_index=True,
    )

    class Meta:
        ordering = ["created_at"]
        indexes = [
            models.Index(fields=["conversation", "created_at"]),
        ]

    def clean(self):
        super().clean()
        if self.role not in dict(self.ROLE_CHOICES):
            raise ValidationError(f"Invalid role '{self.role}'. Only 'user' and 'assistant' are allowed.")
        if not self.content or not self.content.strip():
            raise ValidationError("Message content cannot be empty.")

    def save(self, *args, **kwargs):
        self.clean()
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.role.capitalize()} message in {self.conversation_id}"

    @property
    def people(self) -> list:
        """
        Extract structured person profiles from persisted sources if present.
        Returns empty list if no people discovery items were associated with this turn.
        """
        if not self.sources or not isinstance(self.sources, list):
            return []
        people_list = []
        for src in self.sources:
            if isinstance(src, dict) and src.get("source") == "user":
                person = src.get("person")
                if isinstance(person, dict) and person.get("username"):
                    people_list.append(person)
        return people_list


class PwanimateMessageEmbedding(models.Model):
    """Search vector for one persisted conversation message."""

    STATUS_CHOICES = [
        ("pending", "Pending"),
        ("processing", "Processing"),
        ("completed", "Completed"),
        ("failed", "Failed"),
    ]

    message = models.OneToOneField(
        PwanimateMessage,
        on_delete=models.CASCADE,
        related_name="embedding_record",
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="pwanimate_message_embeddings",
        db_index=True,
    )
    embedding = VectorField(dimensions=768, null=True, blank=True)
    embedding_model = models.CharField(max_length=100, blank=True, default="")
    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default="pending",
        db_index=True,
    )
    error = models.CharField(max_length=255, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [
            models.Index(fields=["user", "status"]),
            models.Index(fields=["user", "embedding_model"]),
        ]


class PwanimateTurnTrace(models.Model):
    """Durable, privacy-scoped trace for replaying and evaluating one turn."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="pwanimate_turn_traces",
        db_index=True,
    )
    conversation = models.ForeignKey(
        PwanimateConversation,
        on_delete=models.CASCADE,
        related_name="turn_traces",
    )
    user_message = models.ForeignKey(
        PwanimateMessage,
        on_delete=models.CASCADE,
        related_name="user_turn_traces",
    )
    assistant_message = models.ForeignKey(
        PwanimateMessage,
        on_delete=models.CASCADE,
        related_name="assistant_turn_traces",
        null=True,
        blank=True,
    )
    request_id = models.CharField(max_length=128, db_index=True)
    prompt_version = models.CharField(max_length=64, blank=True, default="")
    context_version = models.CharField(max_length=64, blank=True, default="")
    retrieval_trace = models.JSONField(default=list, blank=True)
    memory_trace = models.JSONField(default=list, blank=True)
    metadata = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        indexes = [
            models.Index(fields=["user", "created_at"]),
            models.Index(fields=["conversation", "created_at"]),
        ]


class PwanimateMessageFeedback(models.Model):
    """
    A student's verdict on one Spark answer.

    This is the outcome signal. Right now the platform records what was
    served and what it cost, but nothing records whether the answer was
    *right* -- so there is no label to fine-tune on and no way to prove that
    a new model is better than the one it replaces.

    One row per student per answer. A student may change their mind; the
    last verdict wins.
    """

    REASON_CHOICES = [
        ("wrong_answer", "The answer is wrong"),
        ("not_my_document", "It ignored my document"),
        ("too_slow", "It took too long"),
        ("wrong_language", "Wrong language or register"),
        ("too_long", "Too long or too short"),
        ("other", "Something else"),
    ]

    message = models.ForeignKey(
        PwanimateMessage,
        on_delete=models.CASCADE,
        related_name="feedback",
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="pwanimate_feedback",
    )
    helpful = models.BooleanField()
    reason = models.CharField(
        max_length=32,
        choices=REASON_CHOICES,
        blank=True,
        default="",
    )
    comment = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["message", "user"],
                name="uniq_pwanimate_feedback_per_user_per_message",
            ),
        ]
        indexes = [
            models.Index(fields=["message"]),
            models.Index(fields=["user", "created_at"]),
        ]

    def __str__(self):
        verdict = "helpful" if self.helpful else "not helpful"
        return f"{verdict} on message {self.message_id}"


class PwanimateTone(models.TextChoices):
    """Controlled tone choices for Pwanimate assistant interactions."""
    NEUTRAL = "neutral", "Neutral"
    FRIENDLY = "friendly", "Friendly"
    PROFESSIONAL = "professional", "Professional"
    ACADEMIC = "academic", "Academic"


class PwanimateResponseStyle(models.TextChoices):
    """Controlled response style choices for Pwanimate assistant interactions."""
    CONCISE = "concise", "Concise"
    BALANCED = "balanced", "Balanced"
    DETAILED = "detailed", "Detailed"


class PwanimateVoiceStyle(models.TextChoices):
    """Voice presentation styles available for Spark speech."""

    WARM = "warm", "Warm Guide"
    ACADEMIC = "academic", "Focused Academic"


class PwanimateVoiceGender(models.TextChoices):
    """Voice gender preferences available for Spark speech."""

    FEMALE = "female", "Female"
    MALE = "male", "Male"


class PwanimatePreferences(models.Model):
    """
    Dedicated AI assistant personalization preferences for an authenticated student.

    Strictly decoupled from Vasto platform account settings.
    Enforces a strict 1-to-1 relationship with the Django User model.
    """
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="pwanimate_preferences",
        primary_key=True,
    )
    nickname = models.CharField(
        max_length=50,
        blank=True,
        default="",
        help_text="Optional preferred name Pwanimate uses when addressing the student",
    )
    tone = models.CharField(
        max_length=20,
        choices=PwanimateTone.choices,
        default=PwanimateTone.NEUTRAL,
        db_index=True,
        help_text="Assistant conversational tone",
    )
    response_style = models.CharField(
        max_length=20,
        choices=PwanimateResponseStyle.choices,
        default=PwanimateResponseStyle.BALANCED,
        db_index=True,
        help_text="Assistant response formatting style",
    )
    personal_instructions = models.TextField(
        max_length=500,
        blank=True,
        default="",
        help_text="User-authored stylistic guidance for Pwanimate (maximum 500 characters)",
    )
    voice_style = models.CharField(
        max_length=20,
        choices=PwanimateVoiceStyle.choices,
        default=PwanimateVoiceStyle.WARM,
        help_text="Preferred Spark speech style",
    )
    voice_gender = models.CharField(
        max_length=20,
        choices=PwanimateVoiceGender.choices,
        default=PwanimateVoiceGender.FEMALE,
        help_text="Preferred Spark speech voice gender",
    )
    auto_tts_enabled = models.BooleanField(
        default=False,
        help_text="Automatically read new Spark replies aloud",
    )
    personalize_home = models.BooleanField(
        default=True,
        help_text="Personalize the Spark empty state from recent chats",
    )
    empty_state_last_shown = models.JSONField(
        default=list,
        blank=True,
        help_text="Wording-bank line ids shown on the previous empty-state visit",
    )
    empty_state_visit_count = models.PositiveIntegerField(
        default=0,
        help_text="Number of empty-state renders served; feeds the deterministic selection seed",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Pwanimate Preferences"
        verbose_name_plural = "Pwanimate Preferences"

    def clean(self):
        super().clean()
        if self.nickname:
            self.nickname = self.nickname.strip()
            if len(self.nickname) > 50:
                raise ValidationError({"nickname": "Nickname cannot exceed 50 characters."})
        else:
            self.nickname = ""

        if self.tone not in dict(PwanimateTone.choices):
            raise ValidationError({"tone": f"Invalid tone '{self.tone}'. Allowed choices: {PwanimateTone.values}."})

        if self.response_style not in dict(PwanimateResponseStyle.choices):
            raise ValidationError(
                {"response_style": f"Invalid response style '{self.response_style}'. Allowed choices: {PwanimateResponseStyle.values}."}
            )

        if self.personal_instructions:
            self.personal_instructions = self.personal_instructions.strip()
            if len(self.personal_instructions) > 500:
                raise ValidationError({"personal_instructions": "Personal instructions cannot exceed 500 characters."})
        else:
            self.personal_instructions = ""

        if self.voice_style not in dict(PwanimateVoiceStyle.choices):
            raise ValidationError({"voice_style": "Invalid voice style."})
        if self.voice_gender not in dict(PwanimateVoiceGender.choices):
            raise ValidationError({"voice_gender": "Invalid voice gender."})

    def save(self, *args, **kwargs):
        self.clean()
        super().save(*args, **kwargs)

    def __str__(self):
        user_ident = getattr(self.user, "username", str(self.user_id)) if hasattr(self, "user") else str(self.pk)
        return f"PwanimatePreferences({user_ident}, tone={self.tone}, style={self.response_style})"


def pwanimate_attachment_upload_path(instance, filename):
    """
    Generate a safe, collision-free, UUID-based storage path for Pwanimate attachments.
    Never uses untrusted user filenames as filesystem identifiers.
    Format: pwanimate/attachments/%Y/%m/<uuid>.<ext>
    """
    import os
    from django.utils import timezone
    now = timezone.now()
    ext = os.path.splitext(filename)[1].lower()
    return f"pwanimate/attachments/{now.year:04d}/{now.month:02d}/{instance.id}{ext}"


class PwanimateAttachment(models.Model):
    """
    Dedicated model for user chat attachments in Pwanimate.

    Supports images and documents attached to conversational turns,
    strictly bounded to authenticated users and private storage paths.
    """
    ATTACHMENT_TYPE_CHOICES = [
        ('image', 'Image'),
        ('document', 'Document'),
    ]
    PROCESSING_STATUS_CHOICES = [
        ("not_required", "Not required"),
        ("pending", "Pending"),
        ("processing", "Processing"),
        ("ready", "Ready"),
        ("failed", "Failed"),
    ]

    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False,
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="pwanimate_attachments",
        db_index=True,
    )
    conversation = models.ForeignKey(
        PwanimateConversation,
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="attachments",
        db_index=True,
    )
    message = models.ForeignKey(
        PwanimateMessage,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="attachments",
        db_index=True,
    )
    file = models.FileField(
        upload_to=pwanimate_attachment_upload_path,
        max_length=500,
        help_text="Secure, UUID-addressed file path",
    )
    file_name = models.CharField(
        max_length=255,
        help_text="Sanitized original display filename",
    )
    file_size = models.PositiveIntegerField(
        validators=[MinValueValidator(1)],
        help_text="File size in bytes",
    )
    mime_type = models.CharField(
        max_length=100,
        db_index=True,
        help_text="Validated MIME type",
    )
    attachment_type = models.CharField(
        max_length=20,
        choices=ATTACHMENT_TYPE_CHOICES,
        default='document',
        db_index=True,
    )
    processing_status = models.CharField(
        max_length=20,
        choices=PROCESSING_STATUS_CHOICES,
        default="not_required",
        db_index=True,
    )
    processing_error = models.TextField(blank=True, default="")
    processed_at = models.DateTimeField(null=True, blank=True)
    # The one-time vision analysis of an uploaded image. Captured once at
    # upload and reused by every later turn, so a photo is analysed ONCE
    # instead of once per question.
    vision_summary = models.TextField(blank=True, default="")
    vision_model = models.CharField(max_length=120, blank=True, default="")
    # Set when the analysis failed. The image is then dropped from the
    # context (never re-sent) and later turns just carry the note.
    vision_error = models.TextField(blank=True, default="")
    # What to do with an image whose analysis failed: 'ask' (the default —
    # the student is offered the choice once), 'keep' (they want to reuse
    # it, so it stays in the context), 'drop' (never send it again).
    vision_context_policy = models.CharField(max_length=16, default="ask")
    created_at = models.DateTimeField(
        auto_now_add=True,
        db_index=True,
    )

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["user", "-created_at"]),
            models.Index(fields=["conversation", "created_at"]),
            models.Index(fields=["message"]),
        ]

    def __str__(self):
        return f"{self.file_name} ({self.attachment_type}, {self.id})"

    @property
    def extension(self) -> str:
        import os
        return os.path.splitext(self.file_name)[1].lower()

    @property
    def url(self) -> str:
        return f"/api/pwanimate/attachments/{self.id}/view/"

    @property
    def download_url(self) -> str:
        return f"/api/pwanimate/attachments/{self.id}/download/"

    def get_url(self) -> str:
        return self.url

    def get_download_url(self) -> str:
        return self.download_url


class PwanimateAttachmentChunk(models.Model):
    """Private, page-aware extracted text belonging to one chat upload."""

    attachment = models.ForeignKey(
        PwanimateAttachment,
        on_delete=models.CASCADE,
        related_name="chunks",
    )
    chunk_index = models.PositiveIntegerField()
    content = models.TextField()
    content_hash = models.CharField(max_length=64, db_index=True)
    page_number = models.PositiveIntegerField(null=True, blank=True)
    page_end = models.PositiveIntegerField(null=True, blank=True)
    chunk_type = models.CharField(max_length=30, default="text")
    metadata = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["attachment_id", "chunk_index"]
        constraints = [
            models.UniqueConstraint(
                fields=["attachment", "chunk_index"],
                name="pwanimate_attachment_chunk_unique",
            ),
        ]
        indexes = [
            models.Index(fields=["attachment", "page_number"], name="pwan_attach_page_idx"),
        ]


class PwanimateStudySession(models.Model):
    """
    Persistent Study Mode session associated one-to-one with a PwanimateConversation.

    Tracks learning lifecycle (active, paused, completed), objective/current topic,
    persisted Context Rail state (authorized resources and page positions),
    resume-banner dismissal, and the latest valid learning checkpoint.
    """

    STATUS_ACTIVE = "active"
    STATUS_PAUSED = "paused"
    STATUS_COMPLETED = "completed"

    academic_conversation = models.ForeignKey('PwanimateConversation', null=True, blank=True, on_delete=models.SET_NULL, related_name='academic_sessions')
    learning_record = models.ForeignKey('SparkUnitLearningRecord', null=True, blank=True,
        on_delete=models.RESTRICT, related_name='sessions')

    STATUS_CHOICES = [
        (STATUS_ACTIVE, "Active"),
        (STATUS_PAUSED, "Paused"),
        (STATUS_COMPLETED, "Completed"),
    ]

    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False,
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="pwanimate_study_sessions",
        db_index=True,
    )
    conversation = models.OneToOneField(
        PwanimateConversation,
        on_delete=models.CASCADE,
        related_name="study_session",
    )
    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default=STATUS_ACTIVE,
        db_index=True,
    )
    learning_objective = models.TextField(
        blank=True,
        default="",
        help_text="Primary learning objective for this study session",
    )
    current_topic = models.CharField(
        max_length=255,
        blank=True,
        default="",
        help_text="Current topic or focus question",
    )
    unit = models.ForeignKey(
        "documents.AcademicUnit",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        help_text="Enrolled academic unit this study session focuses on",
    )
    unit_label = models.CharField(
        max_length=120,
        blank=True,
        default="",
        help_text="Display label for the unit (custom units allowed)",
    )
    unit_scope = models.CharField(
        max_length=140,
        default="general",
        db_index=True,
        help_text="Dedup key for the per-unit active-session constraint: unit code, normalized label, or 'general'",
    )
    target_goal = models.TextField(
        blank=True,
        default="",
        help_text="End-of-session goal the student or Spark set for this unit",
    )
    target_set_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="When the current target was set; progress restarts on a new target",
    )
    progress_percent = models.PositiveSmallIntegerField(
        default=0,
        help_text="0-100 progress toward target; only assessed answers move it",
    )
    assessment_mode = models.CharField(
        max_length=20,
        blank=True,
        default="",
        help_text="Preferred quiz format: 'immediate' Q+A, 'deferred' answers later, 'mcq'",
    )
    roadmap = models.JSONField(
        default=list,
        blank=True,
        help_text="Study roadmap sections: [{label, status: pending|doing|done}] — coverage gate for progress",
    )
    mastery_percent = models.PositiveSmallIntegerField(
        default=0,
        help_text="0-100 mastery toward target; ONLY correctly assessed test answers move it",
    )
    context_state = models.JSONField(
        default=dict,
        blank=True,
        help_text="Persisted Context Rail state (active/pinned resource descriptors and page positions)",
    )
    latest_checkpoint = models.ForeignKey(
        "PwanimateStudyCheckpoint",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    resume_banner_dismissed_at = models.DateTimeField(
        null=True,
        blank=True,
    )
    started_at = models.DateTimeField(
        auto_now_add=True,
        db_index=True,
    )
    last_active_at = models.DateTimeField(
        auto_now_add=True,
        db_index=True,
    )
    ended_at = models.DateTimeField(
        null=True,
        blank=True,
    )
    updated_at = models.DateTimeField(
        auto_now=True,
    )

    class Meta:
        ordering = ["-last_active_at", "-started_at"]
        indexes = [
            models.Index(
                fields=["user", "status", "-last_active_at"],
                name="pwan_study_usr_st_act_idx",
            ),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["user", "unit_scope"],
                condition=models.Q(status="active"),
                name="pwanimate_unique_active_study_session_per_unit",
            ),
        ]

    def __str__(self):
        title = getattr(self.conversation, "title", "") or self.current_topic or "Study Session"
        return f"{title} ({self.status}, {self.id})"

    def save(self, *args, **kwargs):
        if self.academic_conversation_id and self.academic_conversation.user_id != self.user_id:
            raise ValidationError('Academic binding must belong to the session owner.')
        old_record = None
        if not self._state.adding:
            old_record = type(self).objects.filter(pk=self.pk).values_list('learning_record_id', flat=True).first()
        if old_record and old_record != self.learning_record_id:
            raise ValidationError('A linked session cannot change its learning record.')
        if self.learning_record_id:
            from pwanimate.services.unit_learning import UnitLearningService
            if self.user_id != self.learning_record.user_id or self.unit_id != self.learning_record.academic_unit_id:
                raise ValidationError('Session owner/unit must match its academic record.')
            try:
                UnitLearningService.require_writable(self.learning_record, self.user)
            except (ValueError, LookupError) as exc:
                raise ValidationError(str(exc)) from exc
        return super().save(*args, **kwargs)


class PwanimateStudyCheckpoint(models.Model):
    """
    Compact, structured snapshot of learning progress within a PwanimateStudySession.

    Anchored to the conversation message boundary (`up_to_message`) so that
    resumed sessions can combine the latest valid checkpoint with a bounded
    recent-message window without re-sending the entire transcript.
    """

    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False,
    )
    session = models.ForeignKey(
        PwanimateStudySession,
        on_delete=models.CASCADE,
        related_name="checkpoints",
        db_index=True,
    )
    up_to_message = models.ForeignKey(
        PwanimateMessage,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="study_checkpoints",
    )
    learning_objective = models.TextField(
        blank=True,
        default="",
    )
    current_topic = models.CharField(
        max_length=255,
        blank=True,
        default="",
    )
    concepts_explained = models.JSONField(
        default=list,
        blank=True,
        help_text="Concepts explained by the assistant",
    )
    concepts_demonstrated = models.JSONField(
        default=list,
        blank=True,
        help_text="Concepts demonstrated by the student, with supporting user-message references",
    )
    inferred_understanding = models.TextField(
        blank=True,
        default="",
        help_text="Unverified assistant inference about learner understanding, separated from verified mastery",
    )
    misconceptions = models.JSONField(
        default=list,
        blank=True,
        help_text="Misconceptions or unresolved questions",
    )
    key_discoveries = models.JSONField(
        default=list,
        blank=True,
        help_text="Relevant decisions and discoveries",
    )
    recommended_next_step = models.TextField(
        blank=True,
        default="",
    )
    document_state = models.JSONField(
        default=dict,
        blank=True,
        help_text="Relevant document and page state at the checkpoint boundary",
    )
    created_at = models.DateTimeField(
        auto_now_add=True,
        db_index=True,
    )

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [
            models.Index(
                fields=["session", "-created_at"],
                name="pwan_study_ckpt_sess_idx",
            ),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["session", "up_to_message"],
                condition=models.Q(up_to_message__isnull=False),
                name="pwanimate_unique_study_ckpt_per_msg",
            ),
        ]

    def __str__(self):
        return f"Checkpoint for {self.session_id} (up_to_msg={self.up_to_message_id})"


class PendingAction(models.Model):
    """
    An action Spark proposes and the student has not yet approved.

    Every action Spark takes on the student's behalf goes through here
    first. The tool layer only ever *proposes*; nothing is sent, followed or
    posted until the student confirms. That is the difference between an
    assistant and an agent that can embarrass you.

    The five rules this design implements:

    1. **Confirmation.** The tool creates a pending action and returns it.
       Nothing else happens until the student confirms.
    2. **Idempotency.** One action per (student, action, content). A retry
       returns the existing action instead of sending twice.
    3. **A real dry run.** The proposal carries the exact message that
       would be sent, so the student sees the real thing.
    4. **Rate limits.** Both the number of proposals and the number of
       executed actions are capped per student per hour.
    5. **Undo.** A confirmed action can be undone inside a short window --
       a sent message is soft-deleted, a follow is released.
    """

    ACTION_SEND_MESSAGE = "send_message"
    ACTION_FOLLOW_USER = "follow_user"
    ACTION_TRACK_UNIT = "track_academic_unit"
    ACTION_CHOICES = [
        (ACTION_SEND_MESSAGE, "Send a message"),
        (ACTION_FOLLOW_USER, "Follow a user"),
        (ACTION_TRACK_UNIT, "Track an enrolled academic unit"),
    ]

    STATUS_PENDING = "pending"
    STATUS_CONFIRMED = "confirmed"
    STATUS_CANCELLED = "cancelled"
    STATUS_EXPIRED = "expired"
    STATUS_FAILED = "failed"
    STATUS_UNDONE = "undone"
    STATUS_CHOICES = [
        (STATUS_PENDING, "Pending"),
        (STATUS_CONFIRMED, "Confirmed"),
        (STATUS_CANCELLED, "Cancelled"),
        (STATUS_EXPIRED, "Expired"),
        (STATUS_FAILED, "Failed"),
        (STATUS_UNDONE, "Undone"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="pending_actions",
    )
    conversation = models.ForeignKey(
        "PwanimateConversation",
        on_delete=models.CASCADE,
        related_name="pending_actions",
        null=True,
        blank=True,
    )
    action_type = models.CharField(max_length=32, choices=ACTION_CHOICES, db_index=True)
    params = models.JSONField(default=dict, blank=True)
    # What the student is being asked to approve, in plain words.
    summary = models.TextField(blank=True, default="")
    status = models.CharField(
        max_length=16,
        choices=STATUS_CHOICES,
        default=STATUS_PENDING,
        db_index=True,
    )
    idempotency_key = models.CharField(max_length=64, unique=True)
    result = models.JSONField(default=dict, blank=True)
    error = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    expires_at = models.DateTimeField(db_index=True)
    confirmed_at = models.DateTimeField(null=True, blank=True)
    undone_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["user", "status"]),
            models.Index(fields=["user", "action_type", "created_at"]),
        ]

    def __str__(self):
        return f"{self.action_type} for user {self.user_id} ({self.status})"

    @property
    def is_actionable(self) -> bool:
        return self.status == self.STATUS_PENDING and self.expires_at > timezone.now()


class SparkMemoryPreference(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    enabled = models.BooleanField(default=False)
    consent_version = models.PositiveIntegerField(default=0)
    revision = models.PositiveIntegerField(default=0)
    reset_at = models.DateTimeField(null=True, blank=True)
    automatic_extraction = models.BooleanField(default=False)
    automatic_enabled_at = models.DateTimeField(null=True, blank=True)
    extraction_cutoffs = models.JSONField(default=dict, blank=True)


class SparkConversationDigest(models.Model):
    conversation = models.OneToOneField(PwanimateConversation, on_delete=models.CASCADE)
    through_message = models.ForeignKey(PwanimateMessage, on_delete=models.CASCADE)
    topic = models.CharField(max_length=180)
    summary = models.TextField()
    next_step = models.CharField(max_length=400, blank=True)
    welcome = models.JSONField(default=dict)
    updated_at = models.DateTimeField(auto_now=True)


class SparkStudyPlan(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    title = models.CharField(max_length=180)
    objective = models.TextField(blank=True)
    sessions = models.JSONField(default=list)
    idempotency_key = models.CharField(max_length=100, null=True, blank=True)
    class Meta:
        constraints = [models.UniqueConstraint(fields=["user", "idempotency_key"], name="spark_plan_idempotency")]
    created_at = models.DateTimeField(auto_now_add=True)


class SparkStudyBlock(models.Model):
    """A personal self-study block Spark or the student schedules alongside the official timetable."""
    STATUS_SCHEDULED = 'scheduled'
    STATUS_DONE = 'done'
    STATUS_CANCELLED = 'cancelled'
    STATUS_CHOICES = [(STATUS_SCHEDULED, 'Scheduled'), (STATUS_DONE, 'Done'), (STATUS_CANCELLED, 'Cancelled')]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='spark_study_blocks')
    unit = models.ForeignKey('documents.AcademicUnit', on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    unit_label = models.CharField(max_length=120, blank=True, default='')
    title = models.CharField(max_length=180)
    scheduled_at = models.DateTimeField(db_index=True)
    timezone_name = models.CharField(max_length=80, default='UTC')
    minutes = models.PositiveSmallIntegerField(default=25)
    recurrence = models.CharField(max_length=16, default='none')
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default=STATUS_SCHEDULED, db_index=True)
    source = models.CharField(max_length=10, default='user')
    idempotency_key = models.CharField(max_length=100, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['scheduled_at']
        indexes = [models.Index(fields=['user', 'status', 'scheduled_at'], name='spark_block_user_status_idx')]
        constraints = [models.UniqueConstraint(fields=['user', 'idempotency_key'], name='spark_studyblock_idempotency')]


class SparkAssessment(models.Model):
    """A quiz/test Spark administers inside a study session.

    `questions` stores the answer key server-side only; API serializers must
    strip it. `correct` per item is set exclusively by server-side grading —
    self-reported understanding never counts.
    """
    MODE_IMMEDIATE = 'immediate'   # answer each question as it is asked
    MODE_DEFERRED = 'deferred'     # all questions first, answers reviewed later
    MODE_MCQ = 'mcq'               # multiple-choice only
    MODE_CHOICES = [(MODE_IMMEDIATE, 'Immediate'), (MODE_DEFERRED, 'Deferred'), (MODE_MCQ, 'Multiple choice')]

    STATUS_ACTIVE = 'active'
    STATUS_COMPLETED = 'completed'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    session = models.ForeignKey(PwanimateStudySession, on_delete=models.CASCADE, related_name='assessments')
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='spark_assessments')
    mode = models.CharField(max_length=16, choices=MODE_CHOICES, default=MODE_IMMEDIATE)
    status = models.CharField(max_length=16, default=STATUS_ACTIVE, db_index=True)
    title = models.CharField(max_length=180, blank=True, default='')
    questions = models.JSONField(default=list)
    counts_toward_mastery = models.BooleanField(
        default=True,
        help_text='False for practice packs — graded for feedback but excluded from mastery',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [models.Index(fields=['user', 'status'], name='spark_assess_user_idx')]


class SparkStudyArtifact(models.Model):
    """A durable study material Spark produced for a session: report, practice
    pack reference, or summary — students revisit these to track progress."""
    KIND_REPORT = 'report'
    KIND_SUMMARY = 'summary'
    KIND_PRACTICE = 'practice'
    KIND_CHOICES = [(KIND_REPORT, 'Report'), (KIND_SUMMARY, 'Summary'), (KIND_PRACTICE, 'Practice')]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    session = models.ForeignKey(PwanimateStudySession, on_delete=models.CASCADE, related_name='artifacts')
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='spark_study_artifacts')
    kind = models.CharField(max_length=16, choices=KIND_CHOICES, db_index=True)
    title = models.CharField(max_length=180)
    payload = models.JSONField(default=dict, blank=True)
    markdown = models.TextField(blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [models.Index(fields=['user', 'kind'], name='spark_artifact_user_kind_idx')]


class SparkReminder(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    title = models.CharField(max_length=180)
    due_at = models.DateTimeField(db_index=True)
    timezone_name = models.CharField(max_length=80)
    status = models.CharField(max_length=16, default='scheduled', db_index=True)
    idempotency_key = models.CharField(max_length=100)
    notification_id = models.PositiveIntegerField(unique=True)
    remind_before_minutes = models.PositiveSmallIntegerField(default=0)
    recurrence = models.CharField(max_length=16, default='none')
    alert_at = models.DateTimeField(null=True, blank=True, db_index=True)
    delivered_at = models.DateTimeField(null=True, blank=True)
    push_status = models.CharField(max_length=20, default='pending')
    push_attempts = models.PositiveSmallIntegerField(default=0)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['user', 'idempotency_key'], name='spark_reminder_idempotency')]
        indexes = [models.Index(fields=['status', 'due_at'])]
    created_at = models.DateTimeField(auto_now_add=True)


class SparkReminderDevice(models.Model):
    reminder = models.ForeignKey(SparkReminder, on_delete=models.CASCADE, related_name='devices')
    installation = models.CharField(max_length=100)
    scheduled_at = models.DateTimeField(auto_now=True)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['reminder', 'installation'], name='spark_reminder_device_unique')]


class SparkAgentRun(models.Model):
    """Owner-scoped continuation checkpoint; approval never grants future blanket access."""
    # Lifecycle statuses. 'waiting' covers both input and approval pauses;
    # wait_reason disambiguates ('clarification' | 'approval' | '').
    STATUS_QUEUED = 'queued'
    STATUS_RUNNING = 'running'
    STATUS_WAITING = 'waiting'
    STATUS_INTERRUPTED = 'interrupted'
    STATUS_COMPLETED = 'completed'
    STATUS_FAILED = 'failed'
    STATUS_CANCELLED = 'cancelled'
    STATUS_EXPIRED = 'expired'
    WAIT_CLARIFICATION = 'clarification'
    WAIT_APPROVAL = 'approval'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    user_message = models.OneToOneField(PwanimateMessage, on_delete=models.CASCADE)
    status = models.CharField(max_length=24, default='waiting', db_index=True)
    wait_reason = models.CharField(max_length=24, blank=True, default='')
    snapshot = models.JSONField(default=dict)
    state = models.JSONField(default=dict)
    action_ids = models.JSONField(default=list)
    activity = models.JSONField(default=list)
    # Execution ownership: one attempt owns the run at a time; the lease
    # bounds how long a crashed attempt may hold it before recovery.
    attempt_id = models.CharField(max_length=64, blank=True, default='')
    lease_expires_at = models.DateTimeField(null=True, blank=True)
    cancel_requested = models.BooleanField(default=False)
    # The pending continuation payload (query suffix, note, kind, interaction)
    # captured at claim time so retries re-dispatch identical work.
    continuation = models.JSONField(default=dict, blank=True)
    result_message = models.ForeignKey(
        PwanimateMessage, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='+')
    expires_at = models.DateTimeField()
    updated_at = models.DateTimeField(auto_now=True)
    created_at = models.DateTimeField(auto_now_add=True)


class SparkAgentInteraction(models.Model):
    """A structured question Spark asked during a run, resolved exactly once.

    Free-text clarifications and structured choices share this record so the
    embedded widget, the main composer, and any future client all resolve the
    same pending interaction through one authoritative path. Approval of
    side-effecting actions stays with PendingAction/ActionService — approval
    interactions only reference those actions, they never execute them.
    """
    KIND_CLARIFICATION = 'clarification'
    KIND_APPROVAL = 'approval'
    INPUT_TEXT = 'text'
    INPUT_SINGLE = 'single_choice'
    INPUT_MULTI = 'multi_choice'
    INPUT_CONFIRM = 'confirm'
    # A grouped clarification: `options` holds the question list
    # ([{id,prompt,input_type,options,required,allow_custom_answer}]) and
    # `answer` holds {'answers': {qid: {...}}, 'text': readable summary}.
    INPUT_GROUP = 'group'
    INPUT_CHOICES = [
        (INPUT_TEXT, 'Free text'),
        (INPUT_SINGLE, 'Single choice'),
        (INPUT_MULTI, 'Multiple choice'),
        (INPUT_CONFIRM, 'Confirmation'),
        (INPUT_GROUP, 'Grouped questions'),
    ]
    STATUS_PENDING = 'pending'
    STATUS_ANSWERED = 'answered'
    STATUS_EXPIRED = 'expired'
    STATUS_CANCELLED = 'cancelled'
    STATUS_CHOICES = [
        (STATUS_PENDING, 'Pending'),
        (STATUS_ANSWERED, 'Answered'),
        (STATUS_EXPIRED, 'Expired'),
        (STATUS_CANCELLED, 'Cancelled'),
    ]

    MAX_ANSWER_CHARS = 2000
    MAX_OPTIONS = 8

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    run = models.ForeignKey(SparkAgentRun, on_delete=models.CASCADE, related_name='interactions')
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='spark_interactions')
    conversation = models.ForeignKey(PwanimateConversation, on_delete=models.CASCADE, null=True, blank=True, related_name='spark_interactions')
    kind = models.CharField(max_length=24, default=KIND_CLARIFICATION, db_index=True)
    input_type = models.CharField(max_length=24, choices=INPUT_CHOICES, default=INPUT_TEXT)
    prompt = models.TextField()
    options = models.JSONField(default=list, blank=True)
    allow_custom_answer = models.BooleanField(default=True)
    required = models.BooleanField(default=True)
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default=STATUS_PENDING, db_index=True)
    # Structured answer: {'text': str|None, 'selected': [option_id,...]}
    answer = models.JSONField(null=True, blank=True)
    submitted_via = models.CharField(max_length=32, blank=True, default='')
    version = models.PositiveIntegerField(default=1)
    expires_at = models.DateTimeField(db_index=True)
    resolved_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['created_at']
        indexes = [models.Index(fields=['run', 'status'], name='spark_inter_run_status_idx')]

    def serialize(self):
        payload = {'interaction_id': str(self.id), 'run_id': str(self.run_id),
                'kind': self.kind, 'input_type': self.input_type, 'prompt': self.prompt,
                'options': list(self.options or []), 'allow_custom_answer': self.allow_custom_answer,
                'required': self.required, 'status': self.status,
                'answer': self.answer, 'expires_at': self.expires_at.isoformat(),
                'version': self.version}
        if self.input_type == self.INPUT_GROUP:
            payload['questions'] = list(self.options or [])
        return payload

    def __str__(self):
        return f"{self.kind}/{self.input_type} for run {self.run_id} ({self.status})"


class SparkAgentEvent(models.Model):
    """Append-only journal of public agent execution events.

    The authoritative basis for reconstructing a run's activity trail after
    reconnect. Payloads are the same sanitized public events the SSE stream
    already emits — never raw reasoning, prompts, credentials, or tool
    argument dumps. `seq` is the replay cursor; `dedupe_key` makes journal
    writes idempotent when the same in-memory activity is flushed twice.
    """
    run = models.ForeignKey(SparkAgentRun, on_delete=models.CASCADE, related_name='journal')
    seq = models.PositiveIntegerField()
    type = models.CharField(max_length=48, default='activity')
    payload = models.JSONField(default=dict)
    dedupe_key = models.CharField(max_length=64, blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ['seq']
        constraints = [
            models.UniqueConstraint(fields=['run', 'seq'], name='spark_agentevent_run_seq_uniq'),
            models.UniqueConstraint(fields=['run', 'dedupe_key'], name='spark_agentevent_run_dedupe_uniq'),
        ]
        indexes = [models.Index(fields=['run', 'seq'], name='spark_agentevent_run_seq_idx')]

    def __str__(self):
        return f"event {self.seq} for run {self.run_id} ({self.type})"


class SparkAgentPlanStep(models.Model):
    """One durable step in a run's dynamic plan.

    Mirrored from the planner's checklist each round: stable per-run keys let
    revisions update steps in place instead of churning rows. Completion is
    only as truthful as the reconciled checklist findings it derives from —
    the planner's final review ties 'done' to recorded observations.
    """
    STATUS_PENDING = 'pending'
    STATUS_RUNNING = 'doing'
    STATUS_BLOCKED = 'blocked'
    STATUS_COMPLETED = 'done'
    STATUS_SKIPPED = 'skipped'
    STATUS_FAILED = 'failed'
    STATUS_CANCELLED = 'cancelled'
    STATUS_CHOICES = [
        (STATUS_PENDING, 'Pending'),
        (STATUS_RUNNING, 'In progress'),
        (STATUS_BLOCKED, 'Blocked'),
        (STATUS_COMPLETED, 'Done'),
        (STATUS_SKIPPED, 'Skipped'),
        (STATUS_FAILED, 'Failed'),
        (STATUS_CANCELLED, 'Cancelled'),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    run = models.ForeignKey(SparkAgentRun, on_delete=models.CASCADE, related_name='plan_steps')
    key = models.CharField(max_length=160)
    seq = models.PositiveIntegerField(default=0)
    title = models.CharField(max_length=200)
    description = models.TextField(blank=True, default='')
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default=STATUS_PENDING, db_index=True)
    depends_on = models.JSONField(default=list, blank=True)
    evidence = models.JSONField(default=dict, blank=True)
    finding = models.CharField(max_length=400, blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['seq', 'created_at']
        constraints = [
            models.UniqueConstraint(fields=['run', 'key'], name='spark_planstep_run_key_uniq'),
        ]
        indexes = [models.Index(fields=['run', 'status'], name='spark_planstep_run_status_idx')]

    def __str__(self):
        return f"step {self.seq} '{self.title}' ({self.status})"


class SparkPersonalMemory(models.Model):
    """Owner-authorized durable fact, independent of transcript retention."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    text = models.TextField(max_length=1000)
    purpose = models.CharField(max_length=40, default='personalization')
    status = models.CharField(max_length=16, default='proposed', choices=[
        ('proposed', 'Proposed'), ('approved', 'Approved'), ('rejected', 'Rejected'),
        ('revoked', 'Revoked'), ('superseded', 'Superseded')])
    category = models.CharField(max_length=16, default='semantic', choices=[
        ('semantic', 'Semantic'), ('episodic', 'Episodic'), ('learning', 'Learning')])
    memory_key = models.CharField(max_length=100, blank=True, default='')
    fingerprint = models.CharField(max_length=64, blank=True, default='')
    importance = models.FloatField(default=0.6)
    confidence = models.FloatField(default=1.0)
    automatic = models.BooleanField(default=False)
    last_accessed_at = models.DateTimeField(null=True, blank=True)
    source_conversation = models.ForeignKey(PwanimateConversation, null=True, blank=True, on_delete=models.SET_NULL)
    superseded_by = models.ForeignKey('self', null=True, blank=True, on_delete=models.SET_NULL)
    embedding = VectorField(dimensions=768, null=True, blank=True)
    embedding_model = models.CharField(max_length=100, blank=True, default='')
    embedding_dimensions = models.PositiveSmallIntegerField(default=0)
    # The fact revision that produced the stored vector. Retrieval only accepts
    # a vector whose source revision still matches the current fact revision.
    embedding_source_version = models.PositiveIntegerField(default=0)
    embedding_updated_at = models.DateTimeField(null=True, blank=True)
    version = models.PositiveIntegerField(default=1)
    consent_revision = models.PositiveIntegerField(default=0)
    decided_at = models.DateTimeField(null=True, blank=True)
    source_message = models.ForeignKey(PwanimateMessage, null=True, blank=True, on_delete=models.SET_NULL)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [models.Index(fields=['user', 'status', '-updated_at'], name='spark_memory_owner_state')]
        constraints = [
            models.UniqueConstraint(fields=['user', 'fingerprint'],
                condition=models.Q(status='approved') & ~models.Q(fingerprint=''), name='spark_memory_active_fact'),
            models.CheckConstraint(condition=models.Q(confidence__gte=0, confidence__lte=1), name='spark_memory_confidence'),
            models.CheckConstraint(condition=models.Q(importance__gte=0, importance__lte=1), name='spark_memory_importance'),
        ]


class SparkMemoryExtraction(models.Model):
    """Durable receipt prevents retries (including after deletion) replaying a turn."""
    source_message = models.OneToOneField(PwanimateMessage, on_delete=models.CASCADE)
    completed_message = models.ForeignKey(PwanimateMessage, on_delete=models.CASCADE, related_name='+')
    consent_revision = models.PositiveIntegerField()
    created_at = models.DateTimeField(auto_now_add=True)


class SparkAcademicTrackingPreference(models.Model):
    """Independent of personal-memory consent. Automatic still needs unit authorization."""
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    mode = models.CharField(max_length=16, default='ask', choices=[
        ('ask', 'Ask for each study session/conversation'),
        ('automatic', 'Continue authorized enrolled units'), ('disabled', 'Disabled')])
    revision = models.PositiveIntegerField(default=0)
    changed_at = models.DateTimeField(default=timezone.now)


class SparkUnitLearningRecord(models.Model):
    """Immutable unit/term snapshot of a real student enrollment, not a new enrollment."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='unit_learning_records')
    enrollment = models.ForeignKey('documents.StudentUnitEnrollment', on_delete=models.RESTRICT, related_name='learning_records')
    academic_unit = models.ForeignKey('documents.AcademicUnit', on_delete=models.PROTECT, related_name='+')
    semester = models.ForeignKey('documents.Semester', on_delete=models.PROTECT, related_name='+')
    authorized_at = models.DateTimeField(null=True, blank=True)
    consent_revision = models.PositiveIntegerField(default=0)
    authorized_conversation = models.ForeignKey(PwanimateConversation, null=True, blank=True,
        on_delete=models.SET_NULL, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['enrollment', 'semester'], name='spark_unit_enrollment_term'),
            models.UniqueConstraint(fields=['user', 'academic_unit', 'semester'], name='spark_unit_student_unit_term'),
        ]

    def clean(self):
        super().clean()
        if self.enrollment_id and (self.enrollment.user_id != self.user_id or
                self.enrollment.academic_unit_id != self.academic_unit_id):
            raise ValidationError('Learning record must match the enrollment owner and unit.')
        if not self._state.adding:
            old = type(self).objects.get(pk=self.pk)
            if any(getattr(old, field) != getattr(self, field) for field in
                    ['user_id', 'enrollment_id', 'academic_unit_id', 'semester_id']):
                raise ValidationError('Learning record identity is immutable.')
        elif self.enrollment_id and self.enrollment.semester_id != self.semester_id:
            raise ValidationError('Learning record term must match the enrollment.')

    def save(self, *args, **kwargs):
        self.clean()
        return super().save(*args, **kwargs)


class SparkUnitActivity(models.Model):
    """Only a consented, attributed span; never an entire unfiltered conversation."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    record = models.ForeignKey(SparkUnitLearningRecord, on_delete=models.CASCADE, related_name='activities')
    session = models.ForeignKey(PwanimateStudySession, on_delete=models.RESTRICT, related_name='unit_activities')
    source_message = models.ForeignKey(PwanimateMessage, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    source_conversation = models.ForeignKey(PwanimateConversation, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    topic = models.CharField(max_length=255)
    excerpt = models.CharField(max_length=1000)
    kind = models.CharField(max_length=24, default='study', choices=[
        ('study', 'Study request'), ('difficulty', 'Self-reported difficulty'),
        ('self_report', 'Self-reported understanding')])
    consent_revision = models.PositiveIntegerField()
    occurred_at = models.DateTimeField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['occurred_at', 'id']
        constraints = [models.UniqueConstraint(fields=['record', 'source_message', 'topic'], name='spark_unit_activity_once')]

    def clean(self):
        super().clean()
        if self.session_id and (self.session.learning_record_id != self.record_id or
                self.session.user_id != self.record.user_id):
            raise ValidationError('Activity session must belong to its learning record.')
        if self.source_message_id and (self.source_message.role != 'user' or
                self.source_message.conversation.user_id != self.record.user_id or
                self.source_message.conversation_id != self.source_conversation_id):
            raise ValidationError('Activity source must belong to the student.')

    def save(self, *args, **kwargs):
        self.clean()
        return super().save(*args, **kwargs)


# Models split by responsibility; re-export through the existing model entry point.
from .mastery_models import (SparkUnitConcept, SparkConceptPrerequisite, SparkConceptQuestion,
    SparkConceptEvidence, SparkConceptTransition)
from .teaching_models import SparkTeachingState, SparkTeachingTurn
from .followup_models import SparkFollowUp
from .memory_dispatch_models import SparkMemoryDispatch
