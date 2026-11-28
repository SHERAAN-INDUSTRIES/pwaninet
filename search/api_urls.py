from django.urls import path

from . import api

app_name = 'search_api'

urlpatterns = [
    path('', api.search_results, name='results'),
    path('suggest/', api.search_suggest, name='suggest'),
    path('clear-recent/', api.clear_recent, name='clear_recent'),
]
