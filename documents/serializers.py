"""Django REST Framework serializers for the Document Repository."""

from rest_framework import serializers
from .models import (
    # Academic Domain
    AcademicYear,
    Semester,
    Faculty,
    School,
    Department,
    Programme,
    AcademicUnit,
    # Document Domain
    Category,
    Tag,
    Document,
    DocumentVersion,
    DocumentFile,
    DocumentAuthor,
    DocumentAcademicUnit,
    # Engagement Domain
    DocumentView,
    DocumentDownload,
    DocumentBookmark,
    DocumentRating,
)


# Academic Domain Serializers

class AcademicYearSerializer(serializers.ModelSerializer):
    class Meta:
        model = AcademicYear
        fields = ['id', 'code', 'name', 'start_date', 'end_date', 'is_current']


class SemesterSerializer(serializers.ModelSerializer):
    semester_name = serializers.CharField(source='get_number_display', read_only=True)

    class Meta:
        model = Semester
        fields = ['id', 'number', 'semester_name', 'academic_year', 'start_date', 'end_date', 'is_current']



class FacultySerializer(serializers.ModelSerializer):
    class Meta:
        model = Faculty
        fields = ['id', 'code', 'name', 'description']


class SchoolSerializer(serializers.ModelSerializer):
    faculty_name = serializers.CharField(source='faculty.name', read_only=True)
    
    class Meta:
        model = School
        fields = ['id', 'code', 'name', 'faculty', 'faculty_name', 'description']


class DepartmentSerializer(serializers.ModelSerializer):
    school_name = serializers.CharField(source='school.name', read_only=True)
    
    class Meta:
        model = Department
        fields = ['id', 'code', 'name', 'school', 'school_name', 'description']


class ProgrammeSerializer(serializers.ModelSerializer):
    department_name = serializers.CharField(source='department.name', read_only=True)
    
    class Meta:
        model = Programme
        fields = ['id', 'code', 'name', 'department', 'department_name', 'description']


class AcademicUnitSerializer(serializers.ModelSerializer):
    class Meta:
        model = AcademicUnit
        fields = ['id', 'code', 'name', 'slug', 'credit_hours', 'description', 'is_active']



# Document Domain Serializers

class CategorySerializer(serializers.ModelSerializer):
    class Meta:
        model = Category
        fields = ['id', 'code', 'name', 'description', 'icon', 'is_active']


class TagSerializer(serializers.ModelSerializer):
    class Meta:
        model = Tag
        fields = ['id', 'name', 'slug', 'description', 'usage_count']


class DocumentAuthorSerializer(serializers.ModelSerializer):
    author_name = serializers.SerializerMethodField()
    
    class Meta:
        model = DocumentAuthor
        fields = ['id', 'user', 'name', 'author_name', 'author_type', 'contribution_notes']

    
    def get_author_name(self, obj):
        if obj.user:
            return obj.user.get_full_name() or obj.user.username
        return obj.name


class DocumentFileSerializer(serializers.ModelSerializer):
    size_mb = serializers.ReadOnlyField()
    file_url = serializers.SerializerMethodField()
    preview_url = serializers.ReadOnlyField()
    thumbnail_url = serializers.ReadOnlyField()
    storage_private = serializers.ReadOnlyField()

    class Meta:
        model = DocumentFile
        fields = [
            'id', 'original_filename', 'mime_type', 'extension',
            'size_bytes', 'size_mb', 'checksum', 'thumbnail_path',
            'preview_path', 'processing_status', 'uploaded_at',
            'page_count', 'file_url', 'preview_url', 'thumbnail_url',
            'storage_private'
        ]

    def get_file_url(self, obj):
        """Resolved file URL (media path or private-resource asset endpoint)."""
        try:
            if obj.file:
                return obj.file.url
        except Exception:
            pass
        return None


class DocumentVersionSerializer(serializers.ModelSerializer):
    files = DocumentFileSerializer(many=True, read_only=True)
    created_by_name = serializers.CharField(source='created_by.get_full_name', read_only=True)
    
    class Meta:
        model = DocumentVersion
        fields = [
            'id', 'version_number', 'change_notes', 'created_by',
            'created_by_name', 'created_at', 'is_latest', 'files'
        ]


class DocumentAcademicUnitSerializer(serializers.ModelSerializer):
    academic_unit_code = serializers.CharField(source='academic_unit.code', read_only=True)
    academic_unit_name = serializers.CharField(source='academic_unit.name', read_only=True)
    semester_code = serializers.CharField(source='semester.code', read_only=True)
    semester_name = serializers.CharField(source='semester.name', read_only=True)
    academic_year_code = serializers.CharField(source='academic_year.code', read_only=True)
    
    class Meta:
        model = DocumentAcademicUnit
        fields = [
            'id', 'academic_unit', 'academic_unit_code', 'academic_unit_name',
            'semester', 'semester_code', 'semester_name',
            'academic_year', 'academic_year_code', 'is_primary'
        ]


class DocumentListSerializer(serializers.ModelSerializer):
    id = serializers.UUIDField(source="share_id", read_only=True)
    """Lightweight serializer for document lists."""
    category_name = serializers.CharField(source='category.name', read_only=True)
    category_icon = serializers.CharField(source='category.icon', read_only=True)
    uploaded_by_name = serializers.CharField(source='uploaded_by.get_full_name', read_only=True)
    uploaded_by_username = serializers.CharField(source='uploaded_by.username', read_only=True)
    primary_unit = serializers.SerializerMethodField()
    view_count = serializers.SerializerMethodField()
    download_count = serializers.SerializerMethodField()
    
    class Meta:
        model = Document
        fields = [
            'id', 'title', 'slug', 'description', 'category', 'category_name',
            'category_icon', 'uploaded_by', 'uploaded_by_name', 'uploaded_by_username',
            'visibility', 'status', 'language', 'created_at', 'updated_at',
            'published_at', 'primary_unit', 'view_count', 'download_count'
        ]
    
    def get_primary_unit(self, obj):
        primary = obj.academic_units.filter(is_primary=True).first()
        if primary:
            return {
                'code': primary.academic_unit.code,
                'name': primary.academic_unit.name,
            }
        return None
    
    def get_view_count(self, obj):
        return obj.views.count()
    
    def get_download_count(self, obj):
        return obj.downloads.count()


def _prefetched_related(document, name):
    """Return the prefetched related-manager cache for `name`, or None."""
    cache = getattr(document, '_prefetched_objects_cache', None)
    if cache is None:
        return None
    return cache.get(name)


def latest_version_of(document):
    """Latest DocumentVersion, using the prefetched `versions` cache when present."""
    prefetched = _prefetched_related(document, 'versions')
    if prefetched is not None:
        for version in prefetched:
            if getattr(version, 'is_latest', False):
                return version
        return prefetched[0] if prefetched else None
    return document.latest_version


def first_file_of(version):
    """First DocumentFile of a version, using the prefetched `files` cache when present."""
    if version is None:
        return None
    prefetched = _prefetched_related(version, 'files')
    if prefetched is not None:
        return prefetched[0] if prefetched else None
    return version.files.first()


def primary_unit_of(document):
    """Primary DocumentAcademicUnit (prefetch-aware), else first linked unit."""
    prefetched = _prefetched_related(document, 'academic_units')
    if prefetched is not None:
        fallback = None
        for link in prefetched:
            if getattr(link, 'is_primary', False):
                return link
            if fallback is None:
                fallback = link
        return fallback
    primary = document.academic_units.filter(is_primary=True).first()
    if primary:
        return primary
    return document.academic_units.first()


class DocumentLatestFileSerializer(serializers.Serializer):
    """Compact file summary embedded in document cards."""

    id = serializers.IntegerField()
    original_filename = serializers.CharField()
    mime_type = serializers.CharField()
    extension = serializers.CharField()
    size_bytes = serializers.IntegerField()
    size_mb = serializers.SerializerMethodField()
    page_count = serializers.IntegerField(allow_null=True)
    processing_status = serializers.CharField()
    preview_url = serializers.CharField(allow_null=True)
    thumbnail_url = serializers.CharField(allow_null=True)
    file_url = serializers.SerializerMethodField()

    def get_size_mb(self, obj):
        return round(obj.size_bytes / (1024 * 1024), 2)

    def get_file_url(self, obj):
        try:
            if obj.file:
                return obj.file.url
        except Exception:
            pass
        return None


class DocumentCardSerializer(serializers.ModelSerializer):
    """Lightweight card payload mirroring templates/documents/partials/document_card.html."""

    id = serializers.UUIDField(source='share_id', read_only=True)
    category = serializers.SerializerMethodField()
    uploaded_by = serializers.SerializerMethodField()
    is_processing = serializers.ReadOnlyField()
    unit_label = serializers.SerializerMethodField()
    primary_unit = serializers.SerializerMethodField()
    latest_file = serializers.SerializerMethodField()
    stats = serializers.SerializerMethodField()
    can_manage = serializers.SerializerMethodField()

    class Meta:
        model = Document
        fields = [
            'id', 'title', 'slug', 'category', 'uploaded_by',
            'visibility', 'status', 'is_processing', 'is_available',
            'is_ai_generated', 'language', 'created_at', 'updated_at',
            'published_at', 'unit_label', 'primary_unit', 'latest_file',
            'stats', 'can_manage'
        ]

    def get_category(self, obj):
        if obj.category_id is None:
            return None
        return {
            'id': obj.category.id,
            'code': obj.category.code,
            'name': obj.category.name,
            'icon': obj.category.icon,
        }

    def get_uploaded_by(self, obj):
        user = obj.uploaded_by
        return {
            'id': user.id,
            'username': user.username,
            'full_name': user.get_full_name() or user.username,
        }

    def get_unit_label(self, obj):
        link = primary_unit_of(obj)
        if link is not None and getattr(link, 'academic_unit', None) is not None:
            return link.academic_unit.name or 'General'
        return 'General'

    def get_primary_unit(self, obj):
        link = primary_unit_of(obj)
        if link is None or getattr(link, 'academic_unit', None) is None:
            return None
        return {
            'id': link.academic_unit.id,
            'code': link.academic_unit.code,
            'name': link.academic_unit.name,
        }

    def get_latest_file(self, obj):
        version = latest_version_of(obj)
        if version is None:
            return None
        document_file = first_file_of(version)
        if document_file is None:
            return None
        return DocumentLatestFileSerializer(document_file).data

    def get_stats(self, obj):
        analytics = getattr(obj, 'analytics', None)
        if analytics is not None:
            return {
                'view_count': analytics.view_count,
                'download_count': analytics.download_count,
                'bookmark_count': analytics.bookmark_count,
                'positive_rating_count': analytics.positive_rating_count,
                'negative_rating_count': analytics.negative_rating_count,
            }
        return {
            'view_count': obj.views.count(),
            'download_count': obj.downloads.count(),
            'bookmark_count': obj.bookmarks.count(),
            'positive_rating_count': obj.ratings.filter(rating=1).count(),
            'negative_rating_count': obj.ratings.filter(rating=-1).count(),
        }

    def get_can_manage(self, obj):
        request = self.context.get('request')
        user = getattr(request, 'user', None)
        if user is None or not user.is_authenticated:
            return False
        from .views import user_can_manage_document
        return user_can_manage_document(user, obj)


class DocumentDetailSerializer(serializers.ModelSerializer):
    id = serializers.UUIDField(source="share_id", read_only=True)
    """Detailed serializer for single document view."""
    category = CategorySerializer(read_only=True)
    uploaded_by = serializers.SerializerMethodField()
    academic_units = DocumentAcademicUnitSerializer(many=True, read_only=True)
    tags = TagSerializer(source='document_tags.tag', many=True, read_only=True)
    authors = DocumentAuthorSerializer(many=True, read_only=True)
    latest_version = DocumentVersionSerializer(read_only=True)
    versions = DocumentVersionSerializer(many=True, read_only=True)
    view_count = serializers.SerializerMethodField()
    download_count = serializers.SerializerMethodField()
    bookmark_count = serializers.SerializerMethodField()
    rating_count = serializers.SerializerMethodField()
    average_rating = serializers.SerializerMethodField()
    primary_unit = serializers.SerializerMethodField()
    can_manage = serializers.SerializerMethodField()
    is_bookmarked = serializers.SerializerMethodField()
    user_rating = serializers.SerializerMethodField()
    download_url = serializers.SerializerMethodField()
    related_documents = serializers.SerializerMethodField()
    processing = serializers.SerializerMethodField()
    viewer = serializers.SerializerMethodField()
    engagement_stats = serializers.SerializerMethodField()

    class Meta:
        model = Document
        fields = [
            'id', 'title', 'slug', 'description', 'category', 'uploaded_by',
            'visibility', 'status', 'is_available', 'is_ai_generated',
            'language', 'created_at', 'updated_at',
            'published_at', 'academic_units', 'tags', 'authors', 'latest_version',
            'versions', 'view_count', 'download_count', 'bookmark_count',
            'rating_count', 'average_rating', 'primary_unit', 'can_manage',
            'is_bookmarked', 'user_rating', 'download_url',
            'related_documents', 'processing', 'viewer', 'engagement_stats'
        ]
    
    def get_uploaded_by(self, obj):
        return {
            'id': obj.uploaded_by.id,
            'username': obj.uploaded_by.username,
            'full_name': obj.uploaded_by.get_full_name(),
        }
    
    def get_view_count(self, obj):
        return obj.views.count()
    
    def get_download_count(self, obj):
        return obj.downloads.count()
    
    def get_bookmark_count(self, obj):
        return obj.bookmarks.count()
    
    def get_rating_count(self, obj):
        return obj.ratings.count()
    
    def get_average_rating(self, obj):
        ratings = obj.ratings.all()
        if ratings.exists():
            return sum(r.rating for r in ratings) / len(ratings)
        return None

    def get_primary_unit(self, obj):
        link = primary_unit_of(obj)
        if link is None or getattr(link, 'academic_unit', None) is None:
            return None
        unit = link.academic_unit
        return {
            'id': link.id,
            'academic_unit_id': unit.id,
            'code': unit.code,
            'name': unit.name,
            'is_primary': bool(link.is_primary),
        }

    def get_can_manage(self, obj):
        request = self.context.get('request')
        user = getattr(request, 'user', None)
        if user is None or not user.is_authenticated:
            return False
        from .views import user_can_manage_document
        return user_can_manage_document(user, obj)

    def get_is_bookmarked(self, obj):
        request = self.context.get('request')
        user = getattr(request, 'user', None)
        if user is None or not user.is_authenticated:
            return False
        return obj.bookmarks.filter(user=user).exists()

    def get_user_rating(self, obj):
        request = self.context.get('request')
        user = getattr(request, 'user', None)
        if user is None or not user.is_authenticated:
            return None
        rating = obj.ratings.filter(user=user).first()
        return rating.rating if rating else None

    def get_download_url(self, obj):
        """Signed download-file URL under the stable /documents/api/ prefix."""
        from django.core.signing import TimestampSigner
        from django.urls import reverse

        signer = TimestampSigner()
        token = signer.sign_object(str(obj.share_id))
        return reverse(
            'documents:document-download-file',
            kwargs={'share_id': obj.share_id},
        ) + f'?t={token}'

    def get_related_documents(self, obj):
        from .selectors.document_selectors import DocumentSelector

        related = DocumentSelector.get_related_documents(obj, limit=6)
        request = self.context.get('request')
        return DocumentCardSerializer(related, many=True, context={'request': request}).data

    def _latest_file(self, obj):
        version = latest_version_of(obj)
        return first_file_of(version) if version is not None else None

    def get_processing(self, obj):
        document_file = self._latest_file(obj)
        return {
            'status': obj.status,
            'is_processing': obj.is_processing,
            'file_status': document_file.processing_status if document_file else 'unknown',
            'has_preview': bool(document_file and document_file.preview_path),
            'has_thumbnail': bool(document_file and document_file.thumbnail_path),
        }

    def get_viewer(self, obj):
        version = latest_version_of(obj)
        document_file = first_file_of(version) if version is not None else None
        if document_file is None:
            return None
        file_url = None
        try:
            if document_file.file:
                file_url = document_file.file.url
        except Exception:
            file_url = None
        extension = (document_file.extension or '').lstrip('.').lower()
        title = obj.title or 'Document'
        return {
            'file_id': document_file.id,
            'version_id': version.id if version else None,
            'file_url': file_url,
            'file_type': extension,
            'mime_type': document_file.mime_type,
            'file_name': f'{title}.{extension}' if extension else title,
            'original_filename': document_file.original_filename,
            'size_bytes': document_file.size_bytes,
            'page_count': document_file.page_count,
            'thumbnail_url': document_file.thumbnail_url,
            'preview_url': document_file.preview_url,
            'processing_status': document_file.processing_status,
        }

    def get_engagement_stats(self, obj):
        from .selectors.document_selectors import DocumentSelector

        return DocumentSelector.get_document_statistics(obj.share_id)


# Engagement row serializers for the library subsections

class LibraryBookmarkSerializer(serializers.ModelSerializer):
    document = serializers.SerializerMethodField()

    class Meta:
        model = DocumentBookmark
        fields = ['id', 'notes', 'is_favorite', 'created_at', 'document']

    def get_document(self, obj):
        request = self.context.get('request')
        return DocumentCardSerializer(obj.document, context={'request': request}).data


class LibraryDownloadSerializer(serializers.ModelSerializer):
    document = serializers.SerializerMethodField()
    file = serializers.SerializerMethodField()

    class Meta:
        model = DocumentDownload
        fields = ['id', 'downloaded_at', 'document', 'file']

    def get_document(self, obj):
        request = self.context.get('request')
        return DocumentCardSerializer(obj.document, context={'request': request}).data

    def get_file(self, obj):
        document_file = obj.document_file
        if document_file is None:
            return None
        return {
            'id': document_file.id,
            'original_filename': document_file.original_filename,
            'extension': document_file.extension,
            'mime_type': document_file.mime_type,
            'size_bytes': document_file.size_bytes,
            'size_mb': round(document_file.size_bytes / (1024 * 1024), 2),
        }


class LibraryHistorySerializer(serializers.ModelSerializer):
    document = serializers.SerializerMethodField()

    class Meta:
        model = DocumentView
        fields = ['id', 'viewed_at', 'document']

    def get_document(self, obj):
        request = self.context.get('request')
        return DocumentCardSerializer(obj.document, context={'request': request}).data


class DocumentCreateSerializer(serializers.ModelSerializer):
    id = serializers.UUIDField(source="share_id", read_only=True)
    """Serializer for creating documents."""
    tags = serializers.ListField(child=serializers.CharField(), write_only=True, required=False)
    academic_unit_ids = serializers.ListField(child=serializers.IntegerField(), write_only=True)
    semester_id = serializers.IntegerField(write_only=True)
    academic_year_id = serializers.IntegerField(write_only=True)
    
    class Meta:
        model = Document
        fields = [
            'id', 'title', 'description', 'category', 'visibility', 'language',
            'tags', 'academic_unit_ids', 'semester_id', 'academic_year_id',
            'uploaded_by', 'status'
        ]
        read_only_fields = ['id', 'uploaded_by', 'status']
    
    def create(self, validated_data):
        tags = validated_data.pop('tags', [])
        academic_unit_ids = validated_data.pop('academic_unit_ids', [])
        semester_id = validated_data.pop('semester_id')
        academic_year_id = validated_data.pop('academic_year_id')
        
        if 'uploaded_by' not in validated_data and 'request' in self.context:
            validated_data['uploaded_by'] = self.context['request'].user
            
        document = Document.objects.create(**validated_data)
        
        # Add academic units
        for unit_id in academic_unit_ids:
            DocumentAcademicUnit.objects.create(
                document=document,
                academic_unit_id=unit_id,
                semester_id=semester_id,
                academic_year_id=academic_year_id,
                is_primary=(unit_id == academic_unit_ids[0]),
            )
        
        # Add tags
        for tag_name in tags:
            tag, _ = Tag.objects.get_or_create(
                name=tag_name,
                defaults={'slug': tag_name.lower().replace(' ', '-')}
            )
            document.document_tags.create(tag=tag)
        
        return document


# Engagement Serializers

class DocumentBookmarkSerializer(serializers.ModelSerializer):
    document_title = serializers.CharField(source='document.title', read_only=True)
    
    class Meta:
        model = DocumentBookmark
        fields = ['id', 'document', 'document_title', 'notes', 'is_favorite', 'created_at']


class DocumentRatingSerializer(serializers.ModelSerializer):
    document_title = serializers.CharField(source='document.title', read_only=True)
    
    class Meta:
        model = DocumentRating
        fields = ['id', 'document', 'document_title', 'rating', 'review', 'created_at']
