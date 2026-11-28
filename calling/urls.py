from django.urls import path
from . import views, webhooks

app_name = 'calling'
urlpatterns = [
    path('webhooks/livekit/', webhooks.livekit_webhook, name='livekit-webhook'),
    path('', views.collection, name='collection'),
    path('<uuid:call_id>/', views.detail, name='detail'),
    path('<uuid:call_id>/connection/', views.connection, name='connection'),
]
