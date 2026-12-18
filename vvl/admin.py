from django.contrib import admin

from .models import (VvlAccessGrant, VvlAliasMapping, VvlCanonicalDocument,
                     VvlDerivedArtifact, VvlDocument, VvlDocumentVersion,
                     VvlModerationRecord, VvlOriginalFile, VvlOutboxEvent,
                     VvlProcessingCheckpoint, VvlProcessingRun,
                     VvlProcessingStageRun, VvlSparkIngestionState)


class ReadOnlyAdmin(admin.ModelAdmin):
    """Foundation admin: inspectable, not editable — lifecycle goes through
    services so hashes/events stay consistent."""

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(VvlDocument)
class VvlDocumentAdmin(ReadOnlyAdmin):
    list_display = ('id', 'title', 'status', 'visibility', 'moderation_state', 'owner')
    list_filter = ('status', 'visibility', 'moderation_state')
    search_fields = ('title',)


@admin.register(VvlDocumentVersion)
class VvlDocumentVersionAdmin(ReadOnlyAdmin):
    list_display = ('id', 'document', 'version_number', 'status',
                    'canonical_document_hash', 'spark_eligible')
    list_filter = ('status', 'spark_eligible')


@admin.register(VvlOriginalFile)
class VvlOriginalFileAdmin(ReadOnlyAdmin):
    list_display = ('id', 'version', 'ordinal', 'original_filename', 'size_bytes')


@admin.register(VvlDerivedArtifact)
class VvlDerivedArtifactAdmin(ReadOnlyAdmin):
    list_display = ('id', 'version', 'kind', 'produced_by_stage')


@admin.register(VvlProcessingRun)
class VvlProcessingRunAdmin(ReadOnlyAdmin):
    list_display = ('id', 'version', 'pipeline_version', 'status')


@admin.register(VvlProcessingStageRun)
class VvlProcessingStageRunAdmin(ReadOnlyAdmin):
    list_display = ('id', 'run', 'stage', 'status', 'attempt_count')


@admin.register(VvlProcessingCheckpoint)
class VvlProcessingCheckpointAdmin(ReadOnlyAdmin):
    list_display = ('id', 'stage_run', 'cursor')


@admin.register(VvlCanonicalDocument)
class VvlCanonicalDocumentAdmin(ReadOnlyAdmin):
    list_display = ('id', 'version', 'schema_version', 'canonical_document_hash')


@admin.register(VvlAccessGrant)
class VvlAccessGrantAdmin(ReadOnlyAdmin):
    list_display = ('id', 'document', 'subject_kind', 'subject_id', 'permission')


@admin.register(VvlAliasMapping)
class VvlAliasMappingAdmin(ReadOnlyAdmin):
    list_display = ('id', 'alias_kind', 'alias_value', 'document', 'version')


@admin.register(VvlOutboxEvent)
class VvlOutboxEventAdmin(ReadOnlyAdmin):
    list_display = ('id', 'event_id', 'event_type', 'lane', 'status', 'occurred_at')
    list_filter = ('lane', 'status', 'event_type')


@admin.register(VvlSparkIngestionState)
class VvlSparkIngestionStateAdmin(ReadOnlyAdmin):
    list_display = ('id', 'version', 'index_version_id', 'ack_status')


@admin.register(VvlModerationRecord)
class VvlModerationRecordAdmin(ReadOnlyAdmin):
    list_display = ('id', 'document', 'actor', 'action', 'created_at')
