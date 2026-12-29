"""Browser-facing VVL routes — WP-F2.4/F2.5 + WP-F2.6/F2.7.

Mounted at ``/api/vvl/`` in ``pwaninet/urls.py``. Session-authenticated;
kept separate from the Spark service surface at ``/api/v1/vvl/``.
"""

from django.urls import path

from .web import (VvlDocumentDetailView, VvlDocumentListView,
                  VvlFileContentView, VvlFilePreviewView,
                  VvlGrantListCreateView,
                  VvlGrantRevokeView, VvlModerationActionView,
                  VvlModerationHistoryView, VvlModerationQueueView,
                  VvlModerationSubmitView, VvlUploadView,
                  VvlVersionProcessingView, VvlVersionRetryView)

app_name = 'vvl_web'

urlpatterns = [
    path('uploads/', VvlUploadView.as_view(), name='upload'),
    path('documents/', VvlDocumentListView.as_view(), name='document_list'),
    path('documents/<str:doc_id>/', VvlDocumentDetailView.as_view(),
         name='document_detail'),
    path('documents/<str:doc_id>/versions/<str:version_id>/processing/',
         VvlVersionProcessingView.as_view(), name='version_processing'),
    path('documents/<str:doc_id>/versions/<str:version_id>/retry/',
         VvlVersionRetryView.as_view(), name='version_retry'),
    path('documents/<str:doc_id>/versions/<str:version_id>/files/<int:ordinal>/',
         VvlFileContentView.as_view(), name='file_content'),
    path('documents/<str:doc_id>/versions/<str:version_id>/files/'
         '<int:ordinal>/preview/',
         VvlFilePreviewView.as_view(), name='file_preview'),
    # WP-F2.6 authenticated sharing
    path('documents/<str:doc_id>/grants/',
         VvlGrantListCreateView.as_view(), name='grant_list'),
    path('documents/<str:doc_id>/grants/<int:grant_id>/revoke/',
         VvlGrantRevokeView.as_view(), name='grant_revoke'),
    # WP-F2.7 publication lifecycle
    path('documents/<str:doc_id>/submit/',
         VvlModerationSubmitView.as_view(), name='moderation_submit'),
    path('documents/<str:doc_id>/moderation/history/',
         VvlModerationHistoryView.as_view(), name='moderation_history'),
    path('documents/<str:doc_id>/moderation/<str:action>/',
         VvlModerationActionView.as_view(), name='moderation_action'),
    path('moderation/queue/', VvlModerationQueueView.as_view(),
         name='moderation_queue'),
]
