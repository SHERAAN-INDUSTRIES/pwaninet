from django.urls import path

from .ack import VvlIngestionAckView
from .artifacts import VvlCanonicalArtifactView
from .capabilities import VvlCapabilityView

app_name = 'vvl_api'

urlpatterns = [
    path('spark/capabilities/<str:capability>/',
         VvlCapabilityView.as_view(), name='capability'),
    path('spark/ingestion/ack/',
         VvlIngestionAckView.as_view(), name='ingestion_ack'),
    path('spark/documents/<str:document_version_id>/canonical/',
         VvlCanonicalArtifactView.as_view(), name='canonical_artifact'),
]
