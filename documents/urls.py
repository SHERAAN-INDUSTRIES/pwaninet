from django.urls import path, include
from rest_framework.routers import DefaultRouter
from . import views
from . import api
from .academic import views as academic_views

app_name = 'documents'

# API Router
router = DefaultRouter()
router.register(r'academic-years', api.AcademicYearViewSet, basename='academic-year')
router.register(r'semesters', api.SemesterViewSet, basename='semester')
router.register(r'faculties', api.FacultyViewSet, basename='faculty')
router.register(r'schools', api.SchoolViewSet, basename='school')
router.register(r'departments', api.DepartmentViewSet, basename='department')
router.register(r'programmes', api.ProgrammeViewSet, basename='programme')
router.register(r'academic-units', api.AcademicUnitViewSet, basename='academic-unit')
router.register(r'categories', api.CategoryViewSet, basename='category')
router.register(r'tags', api.TagViewSet, basename='tag')
router.register(r'documents', api.DocumentViewSet, basename='document')
router.register(r'my-documents', api.UserDocumentViewSet, basename='my-document')

urlpatterns = [
    # Repository Home
    path('', views.repository_home, name='home'),
    
    # Search
    path('search/', views.search_results, name='search'),
    path('search/clear/', views.clear_recent_searches, name='clear_recent_searches'),
    path('search-suggestions/', views.search_suggestions_view, name='search_suggestions'),
    
    # Document Details
    path('document/<uuid:share_id>/', views.document_detail, name='document_detail'),
    path('private-resource-files/<int:file_id>/<str:asset>/', views.private_resource_asset, name='private_resource_asset'),
    
    # Document Management
    path('document/<uuid:share_id>/edit/', views.edit_document, name='edit_document'),
    path('document/<uuid:share_id>/delete/', views.delete_document, name='delete_document'),
    path('document/<uuid:share_id>/toggle-availability/', views.toggle_document_availability, name='toggle_availability'),
    path('document/<uuid:share_id>/new-version/', views.upload_new_version, name='new_version'),
    path('document/<uuid:share_id>/delete-modal/', views.delete_document_modal, name='delete_document_modal'),
    
    # Upload Flow
    path('upload/', views.upload_document, name='upload'),
    path('upload/progress/', views.upload_progress, name='upload_progress'),
    
    # My Library
    path('library/', views.my_library, name='my_library'),
    path('library/uploads/', views.my_uploads, name='my_uploads'),
    path('library/resources/', views.my_resources, name='my_resources'),
    path('library/bookmarks/', views.my_bookmarks, name='my_bookmarks'),
    path('library/downloads/', views.my_downloads, name='my_downloads'),
    path('library/history/', views.my_history, name='my_history'),
    path('library/clear-history/', views.clear_history, name='clear_history'),
    
    # Engagement HTMX Endpoints
    path('document/<uuid:share_id>/bookmark/', views.toggle_bookmark, name='toggle_bookmark'),
    path('document/<uuid:share_id>/rate/', views.rate_document, name='rate_document'),
    path('document/<uuid:share_id>/download/', views.serve_download, name='serve_download'),
    path('document/<uuid:share_id>/share/', views.share_document, name='share_document'),
    path('document/<uuid:share_id>/stats/', views.document_stats, name='document_stats'),
    path('user-groups/', views.user_groups_for_sharing, name='user_groups_for_sharing'),
    
    # Academic HTMX Endpoints
    path('academic/', include('documents.academic.urls')),

    # React JSON endpoints (must precede the DRF router include so the
    # explicit paths win over any future router prefix collisions).
    path('api/repository-home/', api.RepositoryHomeView.as_view(), name='api-repository-home'),
    path('api/search/', api.DocumentSearchView.as_view(), name='api-document-search'),
    path('api/search/suggestions/', api.DocumentSearchSuggestionsView.as_view(), name='api-search-suggestions'),
    path('api/search/clear-history/', api.SearchClearHistoryView.as_view(), name='api-search-clear-history'),
    path('api/library/overview/', api.LibraryOverviewView.as_view(), name='api-library-overview'),
    path('api/library/uploads/', api.LibraryUploadsView.as_view(), name='api-library-uploads'),
    path('api/library/resources/', api.LibraryResourcesView.as_view(), name='api-library-resources'),
    path('api/library/bookmarks/', api.LibraryBookmarksView.as_view(), name='api-library-bookmarks'),
    path('api/library/downloads/', api.LibraryDownloadsView.as_view(), name='api-library-downloads'),
    path('api/library/history/', api.LibraryHistoryView.as_view(), name='api-library-history'),
    path('api/library/clear-history/', api.LibraryClearHistoryView.as_view(), name='api-library-clear-history'),
    path('api/upload-context/', api.UploadContextView.as_view(), name='api-upload-context'),
    path('api/user-groups/', api.UserGroupsForSharingView.as_view(), name='api-user-groups'),
    path('api/academic/dashboard/', api.AcademicDashboardView.as_view(), name='api-academic-dashboard'),
    # JSON aliases for the academic workspace endpoints. The underlying views
    # already return JsonResponse for non-HTMX requests, so they double as the
    # React contract without duplicating logic.
    path('api/academic/my-units/', academic_views.student_units_api, name='api-academic-my-units'),
    path('api/academic/my-units/sync/', academic_views.sync_student_units_api, name='api-academic-my-units-sync'),
    path('api/academic/my-units/enroll/', academic_views.enroll_student_unit, name='api-academic-my-units-enroll'),
    path('api/academic/my-units/<int:unit_id>/unenroll/', academic_views.unenroll_student_unit, name='api-academic-my-units-unenroll'),
    path('api/academic/lookup-unit/', academic_views.lookup_academic_unit_api, name='api-academic-lookup-unit'),
    path('api/academic/units-for-context/', academic_views.units_for_context_api, name='api-academic-units-for-context'),
    path('api/academic/timetable/active/', academic_views.timetable_active_api, name='api-academic-timetable-active'),
    path('api/academic/timetable/<int:timetable_id>/status/', academic_views.timetable_status_api, name='api-academic-timetable-status'),
    path('api/academic/timetable/<int:timetable_id>/slot/', academic_views.timetable_slot_mutation_view, name='api-academic-timetable-slot'),
    path('api/academic/profile/update/', academic_views.update_academic_profile_api, name='api-academic-profile-update'),
    path('api/academic/programme-units/add/', academic_views.add_programme_unit_api, name='api-academic-programme-unit-add'),

    # API Endpoints
    path('api/', include(router.urls)),
]
