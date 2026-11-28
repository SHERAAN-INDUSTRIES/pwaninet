from django.shortcuts import get_object_or_404
"""Django REST Framework API viewsets for the Document Repository."""

from rest_framework import viewsets, status, filters
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.permissions import IsAuthenticated, AllowAny, IsAuthenticatedOrReadOnly
from rest_framework.views import APIView
from django_filters.rest_framework import DjangoFilterBackend
from django.db.models import Q, Count
from users.models import GlobalRole
from .permissions import IsDocumentUploaderOrAdmin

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
    DocumentAcademicUnit,
    # Engagement Domain
    DocumentBookmark,
    DocumentRating,
    DocumentView,
    DocumentDownload,
)
from .engagement.models import DocumentAnalytics, DocumentShare
from .serializers import (
    AcademicYearSerializer,
    SemesterSerializer,
    FacultySerializer,
    SchoolSerializer,
    DepartmentSerializer,
    ProgrammeSerializer,
    AcademicUnitSerializer,
    CategorySerializer,
    TagSerializer,
    DocumentListSerializer,
    DocumentDetailSerializer,
    DocumentCreateSerializer,
    DocumentBookmarkSerializer,
    DocumentRatingSerializer,
    DocumentCardSerializer,
    LibraryBookmarkSerializer,
    LibraryDownloadSerializer,
    LibraryHistorySerializer,
)
from .selectors.document_selectors import DocumentSelector


# Academic Domain ViewSets

class AcademicYearViewSet(viewsets.ReadOnlyModelViewSet):
    """API endpoint for academic years."""
    queryset = AcademicYear.objects.all()
    serializer_class = AcademicYearSerializer
    permission_classes = [AllowAny]
    filterset_fields = ['is_current']


class SemesterViewSet(viewsets.ReadOnlyModelViewSet):
    """API endpoint for semesters."""
    queryset = Semester.objects.all()
    serializer_class = SemesterSerializer
    permission_classes = [AllowAny]
    filterset_fields = ['academic_year']


class FacultyViewSet(viewsets.ReadOnlyModelViewSet):
    """API endpoint for faculties."""
    queryset = Faculty.objects.all()
    serializer_class = FacultySerializer
    permission_classes = [AllowAny]


class SchoolViewSet(viewsets.ReadOnlyModelViewSet):
    """API endpoint for schools."""
    queryset = School.objects.all()
    serializer_class = SchoolSerializer
    permission_classes = [AllowAny]
    filterset_fields = ['faculty']


class DepartmentViewSet(viewsets.ReadOnlyModelViewSet):
    """API endpoint for departments."""
    queryset = Department.objects.all()
    serializer_class = DepartmentSerializer
    permission_classes = [AllowAny]
    filterset_fields = ['school']


class ProgrammeViewSet(viewsets.ReadOnlyModelViewSet):
    """API endpoint for programmes."""
    queryset = Programme.objects.all()
    serializer_class = ProgrammeSerializer
    permission_classes = [AllowAny]
    filterset_fields = ['department']


class AcademicUnitViewSet(viewsets.ReadOnlyModelViewSet):
    """API endpoint for academic units."""
    queryset = AcademicUnit.objects.all()
    serializer_class = AcademicUnitSerializer
    permission_classes = [AllowAny]
    filterset_fields = ['is_active']
    search_fields = ['code', 'name']



# Document Domain ViewSets

class CategoryViewSet(viewsets.ReadOnlyModelViewSet):
    """API endpoint for document categories."""
    queryset = Category.objects.filter(is_active=True)
    serializer_class = CategorySerializer
    permission_classes = [AllowAny]


class TagViewSet(viewsets.ReadOnlyModelViewSet):
    """API endpoint for document tags."""
    queryset = Tag.objects.all()
    serializer_class = TagSerializer
    permission_classes = [AllowAny]
    search_fields = ['name']


class DocumentViewSet(viewsets.ModelViewSet):
    lookup_field = "share_id"
    """API endpoint for documents."""
    permission_classes = [IsAuthenticatedOrReadOnly, IsDocumentUploaderOrAdmin]
    filter_backends = [DjangoFilterBackend, filters.SearchFilter, filters.OrderingFilter]
    filterset_fields = ['category', 'visibility', 'status', 'language']
    search_fields = ['title', 'description']
    ordering_fields = ['created_at', 'updated_at', 'published_at', 'title']
    ordering = ['-created_at']
    
    # Actions that must remain reachable for non-ready documents the caller
    # can already see (owner previewing processing, engagement on shared docs).
    _READY_EXEMPT_ACTIONS = {
        'retrieve', 'update', 'partial_update', 'destroy',
        'view', 'download', 'stats', 'download_file',
        'bookmark', 'bookmark_toggle', 'rate', 'share',
        'edit_details', 'toggle_availability',
    }

    def get_permissions(self):
        """Dynamic permissions based on action."""
        if self.action in ['view', 'download', 'stats', 'download_file']:
            return [AllowAny()]
        elif self.action in ['bookmark', 'bookmark_toggle', 'rate', 'share',
                             'edit_details', 'toggle_availability']:
            return [IsAuthenticated()]
        return [IsAuthenticatedOrReadOnly(), IsDocumentUploaderOrAdmin()]

    def get_queryset(self):
        """Filter queryset based on user and status."""
        queryset = Document.objects.select_related(
            'category', 'uploaded_by'
        ).prefetch_related(
            'academic_units__academic_unit',
            'document_tags__tag',
        )
        
        from documents.access_policy import DocumentAccessPolicy
        return queryset.filter(pk__in=DocumentAccessPolicy.authorized_documents(
            self.request.user, require_ready=self.action not in self._READY_EXEMPT_ACTIONS).values('pk'))

    def perform_create(self, serializer):
        """Set uploaded_by on document creation."""
        serializer.save(uploaded_by=self.request.user)

    def perform_destroy(self, instance):
        """
        Soft-delete document by archiving unless hard_delete=true is requested by staff.
        Mirrors views.delete_document: archived documents leave the search index.
        """
        hard_delete = self.request.query_params.get('hard_delete', 'false').lower() == 'true'
        if hard_delete and (self.request.user.is_staff or self.request.user.is_superuser):
            instance.delete()
            return
        instance.status = 'archived'
        instance.save(update_fields=['status'])
        try:
            from .search.models import DocumentSearchIndex
            DocumentSearchIndex.objects.filter(document=instance).delete()
        except Exception:
            pass
    
    def get_serializer_class(self):
        """Return appropriate serializer based on action."""
        if self.action == 'list':
            return DocumentListSerializer
        elif self.action == 'create':
            return DocumentCreateSerializer
        return DocumentDetailSerializer
    
    @action(detail=False, methods=['get'])
    def trending(self, request):
        """Get trending documents."""
        documents = DocumentSelector.get_trending_documents(limit=20)
        serializer = DocumentListSerializer(documents, many=True)
        return Response(serializer.data)
    
    @action(detail=False, methods=['get'])
    def recent(self, request):
        """Get recently added documents."""
        limit = int(request.query_params.get('limit', 20))
        documents = DocumentSelector.list_documents_for_home(limit=limit)
        serializer = DocumentListSerializer(documents, many=True)
        return Response(serializer.data)
    
    @action(detail=False, methods=['get'])
    def by_category(self, request):
        """Get documents by category."""
        category_code = request.query_params.get('category')
        limit = int(request.query_params.get('limit', 20))
        documents = DocumentSelector.get_documents_by_category(category_code, limit)
        serializer = DocumentListSerializer(documents, many=True)
        return Response(serializer.data)
    
    @action(detail=False, methods=['get'])
    def by_unit(self, request):
        """Get documents by academic unit."""
        unit_code = request.query_params.get('unit')
        limit = int(request.query_params.get('limit', 20))
        documents = DocumentSelector.get_documents_by_academic_unit(unit_code, limit)
        serializer = DocumentListSerializer(documents, many=True)
        return Response(serializer.data)
    
    @action(detail=True, methods=['post'])
    def bookmark(self, request, **_kwargs):
        """Bookmark a document."""
        document = self.get_object()
        bookmark, created = DocumentBookmark.objects.get_or_create(
            document=document,
            user=request.user,
            defaults={'is_favorite': False}
        )
        
        if request.data.get('is_favorite') is not None:
            bookmark.is_favorite = request.data['is_favorite']
        
        if request.data.get('notes'):
            bookmark.notes = request.data['notes']
        
        bookmark.save()
        serializer = DocumentBookmarkSerializer(bookmark)
        return Response(serializer.data, status=status.HTTP_200_OK if not created else status.HTTP_201_CREATED)
    
    @action(detail=True, methods=['post'])
    def rate(self, request, **_kwargs):
        """Rate a document."""
        document = self.get_object()
        rating, created = DocumentRating.objects.update_or_create(
            document=document,
            user=request.user,
            defaults={
                'rating': request.data['rating'],
                'review': request.data.get('review', '')
            }
        )
        serializer = DocumentRatingSerializer(rating)
        return Response(serializer.data, status=status.HTTP_200_OK if not created else status.HTTP_201_CREATED)
    
    @action(detail=True, methods=['post'])
    def view(self, request, **_kwargs):
        """Record a document view."""
        document = self.get_object()
        from .engagement.models import DocumentView
        DocumentView.objects.create(
            document=document,
            user=request.user if request.user.is_authenticated else None,
            session_key=request.session.session_key,
            ip_address=self.get_client_ip(request),
            user_agent=request.META.get('HTTP_USER_AGENT', ''),
        )
        return Response({'status': 'recorded'}, status=status.HTTP_201_CREATED)
    
    @action(detail=True, methods=['get'])
    def stats(self, request, **_kwargs):
        """Get document statistics (view count, download count, bookmark count)."""
        document = self.get_object()
        
        from .engagement.models import DocumentView, DocumentDownload, DocumentBookmark
        
        return Response({
            'view_count': document.views.count(),
            'download_count': document.downloads.count(),
            'bookmark_count': document.bookmarks.count(),
            'rating_count': document.ratings.count(),
        })
    
    @action(detail=True, methods=['post'])
    def download(self, request, **_kwargs):
        """Record a document download."""
        document = self.get_object()
        from documents.access_policy import DocumentAccessPolicy
        if not DocumentAccessPolicy.can_read(request.user, document):
            from django.http import Http404
            raise Http404('Document not found')
        file_id = request.data.get('file_id')
        
        from .engagement.models import DocumentDownload
        from .documents.models import DocumentFile
        
        document_file = get_object_or_404(DocumentFile, id=file_id, document_version__document=document) if file_id else document.latest_version.files.first()
        
        DocumentDownload.objects.create(
            document=document,
            document_file=document_file,
            user=request.user if request.user.is_authenticated else None,
            session_key=request.session.session_key,
            ip_address=self.get_client_ip(request),
            user_agent=request.META.get('HTTP_USER_AGENT', ''),
        )
        
        return Response({
            'status': 'recorded',
            'file_url': document_file.storage_path if document_file else None
        }, status=status.HTTP_201_CREATED)

    # ---- React parity actions (mirror the HTMX views in views.py) ----

    def _manageable_document(self, request):
        """Fetch the document and enforce the same manage permission as the HTML views."""
        from .views import user_can_manage_document

        document = self.get_object()
        if not user_can_manage_document(request.user, document):
            return None, Response(
                {'success': False, 'error': 'Permission denied'},
                status=status.HTTP_403_FORBIDDEN,
            )
        return document, None

    @action(detail=True, methods=['post'], url_path='edit-details')
    def edit_details(self, request, **_kwargs):
        """JSON equivalent of views.edit_document (POST branch)."""
        document, error = self._manageable_document(request)
        if error is not None:
            return error

        title = (request.data.get('title') or '').strip()
        if not title:
            return Response(
                {'success': False, 'error': 'Title is required'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        description = (request.data.get('description') or '').strip()
        category_id = request.data.get('category')
        visibility = request.data.get('visibility', document.visibility)
        language = request.data.get('language', document.language)
        academic_unit_id = request.data.get('academic_unit')

        if category_id:
            try:
                document.category = Category.objects.get(id=category_id)
            except (Category.DoesNotExist, ValueError, TypeError):
                return Response(
                    {'success': False, 'error': 'Invalid category'},
                    status=status.HTTP_400_BAD_REQUEST,
                )

        document.title = title
        document.description = description
        if document.is_ai_generated:
            document.visibility = 'private'
        elif visibility in ['public', 'private', 'restricted']:
            document.visibility = visibility
        if language in ['en', 'sw', 'fr', 'other']:
            document.language = language
        document.save()

        if academic_unit_id:
            from .academic.services import DocumentAcademicLinkService
            DocumentAcademicLinkService.link_document_to_unit(
                document=document,
                academic_unit_id=academic_unit_id,
                academic_level_id=request.data.get('academic_level'),
                semester_id=request.data.get('semester'),
                academic_year_id=request.data.get('academic_year'),
                uploader=request.user,
                replace_existing=True,
            )

        try:
            from documents.services.search_service import SearchService
            SearchService().index_document(document)
        except Exception:
            pass

        return Response({
            'success': True,
            'document': DocumentDetailSerializer(
                document, context={'request': request}
            ).data,
        })

    @action(detail=True, methods=['post'], url_path='toggle-availability')
    def toggle_availability(self, request, **_kwargs):
        """JSON equivalent of views.toggle_document_availability."""
        document, error = self._manageable_document(request)
        if error is not None:
            return error

        new_avail = document.toggle_availability()
        try:
            from documents.services.search_service import SearchService
            SearchService().index_document(document)
        except Exception:
            pass

        return Response({
            'success': True,
            'is_available': new_avail,
            'document': DocumentCardSerializer(
                document, context={'request': request}
            ).data,
        })

    @action(detail=True, methods=['post'], url_path='bookmark-toggle')
    def bookmark_toggle(self, request, **_kwargs):
        """True toggle semantics mirroring views.toggle_bookmark."""
        document = self.get_object()
        bookmark, created = DocumentBookmark.objects.get_or_create(
            document=document,
            user=request.user,
        )
        if not created:
            bookmark.delete()
            is_bookmarked = False
        else:
            is_bookmarked = True

        try:
            from .tasks.processing import update_document_analytics
            update_document_analytics.delay(document.id)
        except Exception:
            pass

        return Response({
            'success': True,
            'is_bookmarked': is_bookmarked,
            'bookmark_count': document.bookmarks.count(),
        })

    @action(detail=True, methods=['post'])
    def share(self, request, **_kwargs):
        """JSON equivalent of views.share_document (share_type + group_id)."""
        document = self.get_object()
        latest_version = document.latest_version
        if latest_version and latest_version.files.filter(storage_private=True).exists():
            return Response({
                'success': False,
                'error': 'Private resources cannot be shared. Download the file and upload it as a new document to share it.',
            }, status=status.HTTP_403_FORBIDDEN)
        share_type = request.data.get('share_type')

        if share_type == 'copy_link':
            from .engagement.models import DocumentShare
            DocumentShare.objects.create(
                document=document, user=request.user, platform='copy_link'
            )
            try:
                from .tasks.processing import update_document_analytics
                update_document_analytics.delay(document.id)
            except Exception:
                pass
            return Response({
                'success': True,
                'message': 'Link copied to clipboard',
                'url': request.build_absolute_uri(
                    f'/documents/document/{document.share_id}/'
                ),
            })

        if share_type == 'profile':
            from posts.models import Post
            from .engagement.models import DocumentShare

            course = getattr(request.user, 'course', None)
            doc_thumbnail = None
            document_file = document.latest_version.files.first() if document.latest_version else None
            if document_file and (document_file.thumbnail_path or document_file.preview_path):
                doc_thumbnail = document_file.thumbnail_path or document_file.preview_path

            Post.objects.create(
                author=request.user,
                visibility=request.user.post_privacy,
                course=course,
                gradient_class='none',
                thumbnail=doc_thumbnail,
                content=f'Shared a document: {document.title}',
                shared_document=document,
            )
            DocumentShare.objects.create(
                document=document, user=request.user, platform='profile'
            )
            try:
                from .tasks.processing import update_document_analytics
                update_document_analytics.delay(document.id)
            except Exception:
                pass
            return Response({
                'success': True,
                'message': 'Document shared to your profile',
            })

        if share_type == 'group':
            group_id = request.data.get('group_id')
            if not group_id:
                return Response(
                    {'error': 'Group ID required'}, status=status.HTTP_400_BAD_REQUEST
                )
            from groups.models import Group, Membership, MembershipStatus
            from posts.models import Post
            from .engagement.models import DocumentShare

            try:
                group = Group.objects.get(id=group_id)
            except (Group.DoesNotExist, ValueError, TypeError):
                return Response(
                    {'error': 'Group not found'}, status=status.HTTP_404_NOT_FOUND
                )

            is_member = Membership.objects.filter(
                group=group, user=request.user,
                status=MembershipStatus.APPROVED,
            ).exists()
            if not is_member and group.created_by != request.user and not request.user.is_staff:
                return Response(
                    {'error': 'Not an approved member of this group'},
                    status=status.HTTP_403_FORBIDDEN,
                )

            doc_thumbnail = None
            document_file = document.latest_version.files.first() if document.latest_version else None
            if document_file and (document_file.thumbnail_path or document_file.preview_path):
                doc_thumbnail = document_file.thumbnail_path or document_file.preview_path

            Post.objects.create(
                author=request.user,
                visibility=request.user.post_privacy,
                group=group,
                course=group.course,
                gradient_class='none',
                thumbnail=doc_thumbnail,
                content=f'Shared a document: {document.title}',
                shared_document=document,
            )
            DocumentShare.objects.create(
                document=document, user=request.user, platform='group'
            )
            try:
                from .tasks.processing import update_document_analytics
                update_document_analytics.delay(document.id)
            except Exception:
                pass
            return Response({
                'success': True,
                'message': f'Document shared to {group.name}',
            })

        return Response(
            {'error': 'Invalid share type'}, status=status.HTTP_400_BAD_REQUEST
        )

    @action(detail=True, methods=['get'], url_path='download-file')
    def download_file(self, request, **_kwargs):
        """Stream the document file through the signed-token download view."""
        from .views import serve_download
        return serve_download(
            request,
            self.kwargs.get('pk') or self.kwargs['share_id'],
        )

    def get_client_ip(self, request):
        """Get client IP address."""
        x_forwarded_for = request.META.get('HTTP_X_FORWARDED_FOR')
        if x_forwarded_for:
            ip = x_forwarded_for.split(',')[0]
        else:
            ip = request.META.get('REMOTE_ADDR')
        return ip


class UserDocumentViewSet(viewsets.ReadOnlyModelViewSet):
    lookup_field = "share_id"
    """API endpoint for user's documents."""
    permission_classes = [IsAuthenticated]
    serializer_class = DocumentListSerializer
    
    def get_queryset(self):
        """Get documents for the authenticated user."""
        document_type = self.request.query_params.get('type', 'uploads')
        limit = int(self.request.query_params.get('limit', 20))
        
        documents = DocumentSelector.list_documents_for_user(
            user_id=self.request.user.id,
            document_type=document_type,
            limit=limit
        )
        return documents


# ============== REACT JSON ENDPOINTS (/documents/api/) ==============
# These mirror the Django HTML/HTMX views in views.py for the React client.
# They reuse the same selectors, services and DocumentAccessPolicy checks.


def _card_queryset():
    """Prefetch everything DocumentCardSerializer touches (no N+1)."""
    return Document.objects.select_related(
        'category', 'uploaded_by', 'analytics',
    ).prefetch_related(
        'academic_units__academic_unit',
        'versions__files',
    )


def _serialize_cards(documents, request):
    return DocumentCardSerializer(
        documents, many=True, context={'request': request}
    ).data


def _recent_searches(request):
    raw = request.session.get('recent_searches', [])
    out = []
    for item in raw:
        out.append(item.get('query', '') if isinstance(item, dict) else str(item))
    return [q for q in out if q]


class RepositoryHomeView(APIView):
    """JSON payload for the repository landing page (rails + categories)."""

    permission_classes = [AllowAny]

    def get(self, request):
        categories = Category.objects.filter(is_active=True)
        user = request.user if request.user.is_authenticated else None

        trending = DocumentSelector.get_trending_documents(limit=10, user=user)
        recent = DocumentSelector.list_documents_for_home(limit=10, user=user)
        popular = DocumentSelector.get_popular_documents(limit=10, user=user)

        for_you = []
        if user:
            from recommendations.services.engine import UnifiedRecommendationEngine
            for_you = UnifiedRecommendationEngine.get_for_you_documents(
                user=user, limit=8
            )

        return Response({
            'categories': CategorySerializer(categories, many=True).data,
            'for_you': _serialize_cards(for_you, request),
            'trending': _serialize_cards(trending, request),
            'recent': _serialize_cards(recent, request),
            'popular': _serialize_cards(popular, request),
            'recent_searches': _recent_searches(request),
            'user_context': {
                'programme_code': getattr(getattr(user, 'programme', None), 'code', None),
                'academic_level_name': getattr(getattr(user, 'academic_level', None), 'name', None),
            },
        })


class DocumentSearchView(APIView):
    """JSON equivalent of views.search_results with all filters and sort."""

    permission_classes = [AllowAny]
    FILE_TYPES = ['PDF', 'DOCX', 'PPTX', 'ZIP']

    def get(self, request):
        from .academic.models import (
            AcademicUnit, Semester, AcademicYear, AcademicLevel,
            Programme, School, Department,
        )
        from .academic.services import StudentAcademicEnrollmentService

        query = request.query_params.get('q', '')
        category = request.query_params.get('category')
        academic_unit = request.query_params.get('unit')
        academic_level = request.query_params.get('academic_level')
        semester = request.query_params.get('semester')
        academic_year = request.query_params.get('academic_year')
        programme = request.query_params.get('programme')
        school = request.query_params.get('school')
        department = request.query_params.get('department')
        file_type = request.query_params.get('file_type')
        sort_by = request.query_params.get('sort', 'relevance')
        if sort_by not in {'relevance', 'newest', 'oldest', 'downloads', 'rating'}:
            sort_by = 'relevance'

        my_programme = request.query_params.get('my_programme')
        my_units = request.query_params.get('my_units')
        my_semester = request.query_params.get('my_semester')
        my_level = request.query_params.get('my_level')
        my_academic_year = request.query_params.get('my_academic_year')

        if query:
            recent_searches = request.session.get('recent_searches', [])
            existing = [
                s.get('query', '') if isinstance(s, dict) else s
                for s in recent_searches
            ]
            if query not in existing:
                recent_searches.insert(0, query)
                request.session['recent_searches'] = recent_searches[:5]
                request.session.modified = True

        filters = {}
        if category:
            filters['category'] = category
        if academic_unit:
            filters['academic_unit'] = academic_unit
        if academic_level:
            filters['academic_level'] = academic_level
        if semester:
            filters['semester'] = semester
        if academic_year:
            filters['academic_year'] = academic_year
        if programme:
            filters['programme'] = programme
        if school:
            filters['school'] = school
        if department:
            filters['department'] = department
        if file_type:
            filters['file_type'] = file_type

        if request.user.is_authenticated:
            if my_programme and getattr(request.user, 'programme', None):
                filters['programme'] = request.user.programme.id
            if my_units:
                active_enrollments = StudentAcademicEnrollmentService.get_active_enrollments(request.user)
                if active_enrollments:
                    filters['academic_units'] = [
                        enr.academic_unit_id for enr in active_enrollments
                    ]
                elif getattr(request.user, 'programme', None):
                    from .academic.models import ProgrammeUnit
                    user_units = ProgrammeUnit.objects.filter(
                        programme=request.user.programme
                    ).values_list('academic_unit_id', flat=True)
                    if user_units:
                        filters['academic_units'] = list(user_units)
            if my_semester and getattr(request.user, 'semester', None):
                filters['semester'] = request.user.semester.id
            if my_level and getattr(request.user, 'academic_level', None):
                filters['academic_level'] = request.user.academic_level.id
            if my_academic_year and getattr(request.user, 'academic_year', None):
                filters['academic_year'] = request.user.academic_year.id

        did_you_mean = None
        if query:
            from search.services.unified_search_service import UnifiedSearchService
            did_you_mean = UnifiedSearchService().get_document_did_you_mean(query)

        documents = DocumentSelector.search_documents(
            query=query,
            filters=filters,
            limit=50,
            user=request.user if request.user.is_authenticated else None,
            sort_by=sort_by,
        )

        categories = Category.objects.filter(is_active=True)

        def simple(qs, *fields):
            return [
                {f: getattr(obj, f) for f in fields}
                for obj in qs
            ]

        return Response({
            'query': query,
            'sort_by': sort_by,
            'documents': _serialize_cards(documents, request),
            'did_you_mean': did_you_mean,
            'recent_searches': _recent_searches(request),
            'options': {
                'categories': CategorySerializer(categories, many=True).data,
                'academic_units': simple(
                    AcademicUnit.objects.filter(is_active=True)[:50],
                    'id', 'code', 'name',
                ),
                'semesters': [
                    {'id': s.id, 'number': s.number, 'name': s.get_number_display(),
                     'academic_year': s.academic_year_id}
                    for s in Semester.objects.all()
                ],
                'academic_years': simple(
                    AcademicYear.objects.all(), 'id', 'code', 'name',
                ),
                'academic_levels': simple(
                    AcademicLevel.objects.filter(is_active=True),
                    'id', 'level', 'name',
                ),
                'programmes': simple(
                    Programme.objects.filter(is_active=True),
                    'id', 'code', 'name',
                ),
                'schools': simple(School.objects.all(), 'id', 'code', 'name'),
                'departments': simple(
                    Department.objects.all(), 'id', 'code', 'name',
                ),
                'file_types': self.FILE_TYPES,
            },
        })


class DocumentSearchSuggestionsView(APIView):
    """JSON equivalent of views.search_suggestions_view."""

    permission_classes = [AllowAny]

    def get(self, request):
        q = (request.query_params.get('q') or '').strip()
        if len(q) < 2:
            return Response({'suggestions': []})
        from search.services.unified_search_service import UnifiedSearchService
        suggestions = UnifiedSearchService().get_document_suggestions(q)
        return Response({'suggestions': suggestions})


class SearchClearHistoryView(APIView):
    """JSON equivalent of views.clear_recent_searches."""

    permission_classes = [AllowAny]

    def post(self, request):
        request.session['recent_searches'] = []
        request.session.modified = True
        return Response({'success': True})


class _LibraryBase(APIView):
    permission_classes = [IsAuthenticated]


class LibraryOverviewView(_LibraryBase):
    """JSON equivalent of views.my_library (stats + recent activity)."""

    def get(self, request):
        user = request.user
        upload_count = Document.objects.filter(
            uploaded_by=user, is_ai_generated=False,
        ).exclude(status='archived').count()
        resource_count = Document.objects.filter(
            uploaded_by=user, is_ai_generated=True,
        ).exclude(status='archived').count()
        bookmark_count = DocumentBookmark.objects.filter(user=user).count()
        download_count = DocumentDownload.objects.filter(user=user).count()
        view_count = DocumentView.objects.filter(user=user).count()

        recent_uploads = _card_queryset().filter(
            uploaded_by=user, is_ai_generated=False,
        ).exclude(status='archived').select_related('category').order_by(
            '-created_at'
        )[:5]
        recent_bookmarks = (
            DocumentBookmark.objects.filter(user=user)
            .select_related('document__category', 'document__uploaded_by',
                            'document__analytics')
            .prefetch_related('document__academic_units__academic_unit',
                              'document__versions__files')
            .order_by('-created_at')[:5]
        )

        return Response({
            'upload_count': upload_count,
            'resource_count': resource_count,
            'bookmark_count': bookmark_count,
            'download_count': download_count,
            'view_count': view_count,
            'recent_uploads': _serialize_cards(recent_uploads, request),
            'recent_bookmarks': LibraryBookmarkSerializer(
                recent_bookmarks, many=True, context={'request': request}
            ).data,
            'has_processing_uploads': any(
                doc.is_processing for doc in recent_uploads
            ),
        })


class LibraryUploadsView(_LibraryBase):
    """JSON equivalent of views.my_uploads."""

    def get(self, request):
        documents = DocumentSelector.list_documents_for_user(
            user_id=request.user.id, document_type='uploads', limit=50,
        )
        return Response({
            'documents': _serialize_cards(documents, request),
            'has_processing_uploads': any(
                doc.is_processing for doc in documents
            ),
        })


class LibraryResourcesView(_LibraryBase):
    """JSON equivalent of views.my_resources (AI-generated documents)."""

    def get(self, request):
        documents = _card_queryset().filter(
            uploaded_by=request.user, is_ai_generated=True,
        ).exclude(status='archived').order_by('-created_at')[:100]
        return Response({
            'documents': _serialize_cards(documents, request),
            'resource_count': documents.count(),
            'has_processing_uploads': any(
                doc.is_processing for doc in documents
            ),
        })


class LibraryBookmarksView(_LibraryBase):
    """JSON equivalent of views.my_bookmarks."""

    def get(self, request):
        bookmarks = (
            DocumentBookmark.objects.filter(user=request.user)
            .select_related('document__category', 'document__uploaded_by',
                            'document__analytics')
            .prefetch_related('document__academic_units__academic_unit',
                              'document__versions__files')
            .order_by('-created_at')
        )
        return Response({
            'bookmarks': LibraryBookmarkSerializer(
                bookmarks, many=True, context={'request': request}
            ).data,
        })


class LibraryDownloadsView(_LibraryBase):
    """JSON equivalent of views.my_downloads."""

    def get(self, request):
        downloads = (
            DocumentDownload.objects.filter(user=request.user)
            .select_related('document__category', 'document__uploaded_by',
                            'document__analytics', 'document_file')
            .prefetch_related('document__academic_units__academic_unit',
                              'document__versions__files')
            .order_by('-downloaded_at')
        )
        return Response({
            'downloads': LibraryDownloadSerializer(
                downloads, many=True, context={'request': request}
            ).data,
        })


class LibraryHistoryView(_LibraryBase):
    """JSON equivalent of views.my_history."""

    def get(self, request):
        views = (
            DocumentView.objects.filter(user=request.user)
            .select_related('document__category', 'document__uploaded_by',
                            'document__analytics')
            .prefetch_related('document__academic_units__academic_unit',
                              'document__versions__files')
            .order_by('-viewed_at')
        )
        return Response({
            'views': LibraryHistorySerializer(
                views, many=True, context={'request': request}
            ).data,
        })


class LibraryClearHistoryView(_LibraryBase):
    """JSON equivalent of views.clear_history."""

    def post(self, request):
        DocumentView.objects.filter(user=request.user).delete()
        return Response({'success': True})


class UploadContextView(APIView):
    """Form context for the upload page: categories, academic pickers, defaults."""

    permission_classes = [IsAuthenticated]

    def get(self, request):
        from .academic.models import (
            AcademicUnit, Semester, AcademicYear, Programme, ProgrammeUnit,
        )
        from .academic.services import StudentAcademicEnrollmentService
        from documents.services.direct_upload_service import (
            ALLOWED_EXTENSIONS, MAX_BYTES,
        )

        categories = Category.objects.filter(is_active=True).order_by('name')
        other_cat = Category.objects.filter(
            Q(code__iexact='other') | Q(name__iexact='Other')
        ).first()

        summary = StudentAcademicEnrollmentService.get_student_academic_summary(request.user)

        req_prog = request.query_params.get('programme')
        if req_prog and str(req_prog).isdigit():
            selected_programme = Programme.objects.filter(
                pk=int(req_prog), is_active=True
            ).first() or summary['programme']
        else:
            selected_programme = summary['programme']

        req_level = request.query_params.get('level') or request.query_params.get('year')
        if req_level and str(req_level).isdigit():
            selected_level_obj = StudentAcademicEnrollmentService.resolve_or_ensure_academic_level(int(req_level))
        else:
            selected_level_obj = summary['academic_level'] or StudentAcademicEnrollmentService.resolve_or_ensure_academic_level(1)

        req_sem = request.query_params.get('semester')
        if req_sem and str(req_sem).isdigit() and int(req_sem) in (1, 2):
            selected_semester_num = int(req_sem)
        else:
            selected_semester_num = summary['semester_number'] if summary['semester_number'] in (1, 2) else 1

        req_unit_id = request.query_params.get('unit')
        selected_unit_id = int(req_unit_id) if (req_unit_id and str(req_unit_id).isdigit()) else None

        if selected_unit_id and selected_programme and not (req_level or req_sem):
            pu_match = (
                ProgrammeUnit.objects.filter(
                    programme=selected_programme, academic_unit_id=selected_unit_id
                ).select_related('academic_level', 'semester').first()
            )
            if pu_match:
                if pu_match.academic_level:
                    selected_level_obj = pu_match.academic_level
                if pu_match.semester and pu_match.semester.number in (1, 2):
                    selected_semester_num = pu_match.semester.number

        academic_levels = []
        for yr_num in range(1, 5):
            lvl = StudentAcademicEnrollmentService.resolve_or_ensure_academic_level(yr_num)
            if lvl:
                academic_levels.append({'id': lvl.id, 'level': lvl.level, 'name': lvl.name})

        context_units = []
        if selected_programme:
            context_units = StudentAcademicEnrollmentService.get_units_for_context(
                programme_id=selected_programme.id,
                academic_level_ident=selected_level_obj.level if selected_level_obj else 1,
                semester_ident=selected_semester_num,
            )

        if selected_unit_id and not any(u['id'] == selected_unit_id for u in context_units):
            explicit_unit = AcademicUnit.objects.filter(pk=selected_unit_id, is_active=True).first()
            if explicit_unit:
                context_units.insert(0, {
                    'id': explicit_unit.id,
                    'code': explicit_unit.code,
                    'name': explicit_unit.name,
                    'is_elective': False,
                    'shared_programme_codes': [],
                    'document_count': 0,
                })

        programmes = Programme.objects.filter(is_active=True).select_related(
            'department__school'
        ).order_by('name')

        enrolled_unit_ids = set(summary.get('enrolled_unit_ids') or [])

        return Response({
            'categories': CategorySerializer(categories, many=True).data,
            'other_category_id': other_cat.id if other_cat else None,
            'programmes': [
                {
                    'id': p.id, 'code': p.code, 'name': p.name,
                    'department_name': getattr(
                        getattr(p, 'department', None), 'name', ''
                    ),
                }
                for p in programmes
            ],
            'academic_summary': {
                'programme_id': summary.get('programme_id'),
                'programme_code': summary.get('programme_code'),
                'programme_name': summary.get('programme_name'),
                'academic_level_number': summary.get('academic_level_number'),
                'academic_level_name': summary.get('academic_level_name'),
                'semester_number': summary.get('semester_number'),
                'academic_year_code': summary.get('academic_year_code'),
                'enrolled_units': summary.get('enrolled_units'),
                'enrolled_count': summary.get('enrolled_count'),
            },
            'selected_programme_id': selected_programme.id if selected_programme else None,
            'selected_level_num': selected_level_obj.level if selected_level_obj else 1,
            'selected_semester_num': selected_semester_num,
            'selected_unit_id': selected_unit_id,
            'context_units': [
                {**u, 'is_enrolled': u.get('id') in enrolled_unit_ids}
                for u in context_units
            ],
            'academic_levels': academic_levels,
            'semesters': [
                {'id': s.id, 'number': s.number, 'name': s.get_number_display(),
                 'academic_year': s.academic_year_id}
                for s in Semester.objects.all()
            ],
            'academic_years': [
                {'id': y.id, 'code': y.code, 'name': y.name}
                for y in AcademicYear.objects.all()
            ],
            'allowed_extensions': list(ALLOWED_EXTENSIONS),
            'max_bytes': MAX_BYTES,
        })


class UserGroupsForSharingView(APIView):
    """JSON equivalent of views.user_groups_for_sharing."""

    permission_classes = [IsAuthenticated]

    def get(self, request):
        from groups.models import Membership, MembershipStatus
        memberships = (
            Membership.objects.filter(
                user=request.user, status=MembershipStatus.APPROVED,
            ).select_related('group').order_by('group__name')
        )
        return Response({
            'groups': [
                {
                    'id': m.group.id,
                    'name': m.group.name,
                    'description': m.group.description or '',
                }
                for m in memberships
            ],
        })


class AcademicDashboardView(APIView):
    """JSON payload for the VASTO Student Dashboard academic workspace."""

    permission_classes = [IsAuthenticated]

    def get(self, request):
        from .academic.views import build_academic_dashboard_payload
        return Response(build_academic_dashboard_payload(request))
