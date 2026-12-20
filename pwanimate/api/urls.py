"""
Pwanimate API URL Configuration.
"""

from pwanimate.api.study_context import StudyContextView
from django.urls import path
from pwanimate.api.views import (
    PwanimateAttachmentDownloadView,
    PwanimateAttachmentMediaView,
    PwanimateAttachmentStatusView,
    PwanimateAttachmentUploadView,
    PwanimateAttachmentVisionPolicyView,
    PwanimateChatView,
    PwanimateCollectionListCreateView,
    PwanimateConversationDetailView,
    PwanimateConversationListView,
    PwanimateContextDocumentSearchView,
    PwanimateEmptyStateView,
    PwanimateActionView,
    PwanimateFeedbackSummaryView,
    PwanimateGeneratedResourceView,
    PwanimateMessageFeedbackView,
    PwanimateOfflineDocumentFileView,
    PwanimateOfflineDocumentSaveView,
    PwanimateOfflineDocumentView,
    PwanimateOfflineLibraryView,
    PwanimatePreferencesView,
    PwanimateQuotaStatusView,
    PwanimateSpeechSynthesisView,
    PwanimateStudyCheckpointView,
    PwanimateStudySessionDetailView,
    PwanimateStudySessionListView,
    PwanimateStudySessionStatusView,
    PwanimateStudySummarySaveCollectionView,
    PwanimateStudySummaryView,
    PwanimateVoiceTranscriptionView,
)
from pwanimate.billing.api import (
    PwanimateBillingDarajaCallbackView,
    PwanimateBillingDemoCompleteView,
    PwanimateBillingQuotaView,
    PwanimateBillingStkView,
    PwanimateBillingSubscriptionView,
    PwanimateBillingTiersView,
    PwanimateBillingUsageView,
)

from pwanimate.api.teaching import TeachingStateView

app_name = "pwanimate_api"

from pwanimate.api.unit_learning import AcademicUnitsView, AcademicDetectionView, UnitLearningRecordView
from pwanimate.api.concept_mastery import (UnitConceptListView, UnitMasterySummaryView,
    ConceptDetailView, ConceptRecalculateView, ConceptEvidenceView, ConceptAssessmentView)

from pwanimate.api.study_assistant import (AssessmentView, MemoryView, MemoryDetailView, StudyReportView,
                                           WelcomeView, ReminderView, ReminderDeviceView, StudyPlansView)

from pwanimate.api.agent_runs import (
    AgentRunCancelView, AgentRunEventsView, AgentRunRetryView, AgentRunView, AgentRunStreamView,
)
from pwanimate.api.followups import FollowUpExecuteView
from pwanimate.api.sara_capabilities import SaraCapabilityView

urlpatterns = [
    path('study-context/<uuid:conversation_id>/', StudyContextView.as_view(), name='study-context'),
    path("study-sessions/<uuid:session_id>/teaching/", TeachingStateView.as_view(), name="teaching-state"),
    path('academic/records/<uuid:record_id>/concepts/', UnitConceptListView.as_view(), name='unit_concepts'),
    path('academic/records/<uuid:record_id>/mastery/', UnitMasterySummaryView.as_view(), name='unit_mastery'),
    path('academic/concepts/<uuid:concept_id>/', ConceptDetailView.as_view(), name='concept_detail'),
    path('academic/concepts/<uuid:concept_id>/evidence/', ConceptEvidenceView.as_view(), name='concept_evidence'),
    path('academic/concepts/<uuid:concept_id>/recalculate/', ConceptRecalculateView.as_view(), name='concept_recalculate'),
    path('academic/concepts/<uuid:concept_id>/assessments/', ConceptAssessmentView.as_view(), name='concept_assessments'),
    path('academic/', AcademicUnitsView.as_view(), name='academic_units'),
    path('academic/detect/', AcademicDetectionView.as_view(), name='academic_detect'),
    path('academic/records/<uuid:record_id>/', UnitLearningRecordView.as_view(), name='unit_learning_record'),
    path('agent-runs/<uuid:run_id>/', AgentRunView.as_view(), name='agent_run'),
    path('agent-runs/<uuid:run_id>/stream/', AgentRunStreamView.as_view(), name='agent_run_stream'),
    path('agent-runs/<uuid:run_id>/events/', AgentRunEventsView.as_view(), name='agent_run_events'),
    path('agent-runs/<uuid:run_id>/cancel/', AgentRunCancelView.as_view(), name='agent_run_cancel'),
    path('agent-runs/<uuid:run_id>/retry/', AgentRunRetryView.as_view(), name='agent_run_retry'),
    path('follow-ups/<uuid:follow_up_id>/execute/', FollowUpExecuteView.as_view(), name='follow_up_execute'),
    path('sara/capabilities/<str:capability>/', SaraCapabilityView.as_view(), name='sara_capability'),
    path('memory/', MemoryView.as_view(), name='memory'),
    path('memory/welcome/', WelcomeView.as_view(), name='memory_welcome'),
    path('memory/<uuid:memory_id>/', MemoryDetailView.as_view(), name='memory_detail'),
    path('reminders/', ReminderView.as_view(), name='reminders'),
    path('reminders/<uuid:reminder_id>/', ReminderView.as_view(), name='reminder_detail'),
    path('reminders/<uuid:reminder_id>/device/', ReminderDeviceView.as_view(), name='reminder_device'),
    path('study-plans/', StudyPlansView.as_view(), name='study_plans'),
    path("chat/", PwanimateChatView.as_view(), name="chat"),
    path("billing/quota/", PwanimateBillingQuotaView.as_view(), name="billing_quota"),
    path("billing/usage/", PwanimateBillingUsageView.as_view(), name="billing_usage"),
    path("billing/tiers/", PwanimateBillingTiersView.as_view(), name="billing_tiers"),
    path("billing/subscription/", PwanimateBillingSubscriptionView.as_view(), name="billing_subscription"),
    path("billing/mpesa/stk/", PwanimateBillingStkView.as_view(), name="billing_mpesa_stk"),
    path("billing/mpesa/callback/", PwanimateBillingDarajaCallbackView.as_view(), name="billing_mpesa_callback"),
    path("billing/mpesa/demo-complete/", PwanimateBillingDemoCompleteView.as_view(), name="billing_mpesa_demo"),
    path("messages/<int:message_id>/resources/", PwanimateGeneratedResourceView.as_view(), name="generated_resource"),
    path("messages/<int:message_id>/feedback/", PwanimateMessageFeedbackView.as_view(), name="message_feedback"),
    path("feedback/summary/", PwanimateFeedbackSummaryView.as_view(), name="feedback_summary"),
    path("actions/", PwanimateActionView.as_view(), name="action_list"),
    path("actions/<uuid:action_id>/", PwanimateActionView.as_view(), name="action_decision"),
    path("conversations/", PwanimateConversationListView.as_view(), name="conversation_list"),
    path("conversations/<uuid:conversation_id>/", PwanimateConversationDetailView.as_view(), name="conversation_detail"),
    path("study-sessions/", PwanimateStudySessionListView.as_view(), name="study_session_list"),
    path("study-sessions/<uuid:session_id>/", PwanimateStudySessionDetailView.as_view(), name="study_session_detail"),
    path("study-sessions/<uuid:session_id>/status/", PwanimateStudySessionStatusView.as_view(), name="study_session_status"),
    path("study-sessions/<uuid:session_id>/checkpoint/", PwanimateStudyCheckpointView.as_view(), name="study_session_checkpoint"),
    path("study-sessions/<uuid:session_id>/summary/", PwanimateStudySummaryView.as_view(), name="study_session_summary"),
    path(
        "study-sessions/<uuid:session_id>/summary/save-to-collection/",
        PwanimateStudySummarySaveCollectionView.as_view(),
        name="study_session_save_collection",
    ),
    path("study-sessions/<uuid:session_id>/assessments/", AssessmentView.as_view(), name="study_session_assessments"),
    path("study-sessions/<uuid:session_id>/report/", StudyReportView.as_view(), name="study_session_report"),
    path("collections/", PwanimateCollectionListCreateView.as_view(), name="collection_list_create"),
    path("preferences/", PwanimatePreferencesView.as_view(), name="preferences"),
    path("empty-state/", PwanimateEmptyStateView.as_view(), name="empty_state"),
    path("quota-status/", PwanimateQuotaStatusView.as_view(), name="quota_status"),
    path("voice/transcribe/", PwanimateVoiceTranscriptionView.as_view(), name="voice_transcribe"),
    path("voice/synthesize/", PwanimateSpeechSynthesisView.as_view(), name="voice_synthesize"),
    path("context/documents/", PwanimateContextDocumentSearchView.as_view(), name="context_document_search"),
    path("offline/library/", PwanimateOfflineLibraryView.as_view(), name="offline_library"),
    path("offline/documents/<uuid:share_id>/", PwanimateOfflineDocumentView.as_view(), name="offline_document"),
    path("offline/documents/<uuid:share_id>/file/", PwanimateOfflineDocumentFileView.as_view(), name="offline_document_file"),
    path("offline/documents/<uuid:share_id>/save/", PwanimateOfflineDocumentSaveView.as_view(), name="offline_document_save"),
    path("attachments/upload/", PwanimateAttachmentUploadView.as_view(), name="attachment_upload"),
    path("attachments/<uuid:attachment_id>/status/", PwanimateAttachmentStatusView.as_view(), name="attachment_status"),
    path("attachments/<uuid:attachment_id>/vision-policy/", PwanimateAttachmentVisionPolicyView.as_view(), name="attachment_vision_policy"),
    path("attachments/<uuid:attachment_id>/view/", PwanimateAttachmentMediaView.as_view(), name="attachment_view"),
    path("attachments/<uuid:attachment_id>/download/", PwanimateAttachmentDownloadView.as_view(), name="attachment_download"),
]
