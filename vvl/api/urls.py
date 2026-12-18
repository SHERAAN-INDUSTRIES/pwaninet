from django.urls import path

from .ack import VvlIngestionAckView
from .capabilities import VvlCapabilityView

app_name = 'vvl_api'

urlpatterns = [
    path('spark/capabilities/<str:capability>/',
         VvlCapabilityView.as_view(), name='capability'),
    path('spark/ingestion/ack/',
         VvlIngestionAckView.as_view(), name='ingestion_ack'),
]
