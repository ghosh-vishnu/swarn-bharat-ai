from django.urls import path

from .views import AdminAttemptListView, AttemptListView, UsageView

urlpatterns = [
    path("usage", UsageView.as_view()),
    path("usage/attempts", AttemptListView.as_view()),
    path("admin/ai-usage", AdminAttemptListView.as_view()),
]
