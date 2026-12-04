from django.urls import path
from rest_framework.routers import SimpleRouter
from .intelligence_views import AnalysisView, IntelligenceStatusView

from .views import (
    AdminDashboardView,
    AuditViewSet,
    DashboardView,
    NotificationViewSet,
    PolicyViewSet,
    ProgressView,
    InsightsView,
)

router = SimpleRouter(trailing_slash=False)
router.register("admin/audit-logs", AuditViewSet, basename="audit")
router.register("admin/learning-policies", PolicyViewSet, basename="learning-policy")
router.register("notifications", NotificationViewSet, basename="notification")
urlpatterns = router.urls + [
    path("progress", ProgressView.as_view()),
    path("dashboard", DashboardView.as_view()),
    path('dashboard/insights', InsightsView.as_view()),
    path('dashboard/personalization', AnalysisView.as_view(kind='dashboard')),
    path('intelligence-reports/<uuid:request_id>', IntelligenceStatusView.as_view()),
    path("admin/dashboard", AdminDashboardView.as_view()),
]
