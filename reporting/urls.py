from django.urls import path
from rest_framework.routers import SimpleRouter
from .intelligence_views import AnalysisView, IntelligenceStatusView
from .communications import AnnouncementViewSet, EmailDeliveryCallbackView, NotificationPreferencesView, EmailDeliveryViewSet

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
router.register("admin/announcements", AnnouncementViewSet, basename="announcement")
router.register("admin/email-deliveries", EmailDeliveryViewSet, basename="email-delivery")
urlpatterns = router.urls + [
    path("notification-preferences", NotificationPreferencesView.as_view()),
    path("email/delivery-callback", EmailDeliveryCallbackView.as_view()),
    path("progress", ProgressView.as_view()),
    path("dashboard", DashboardView.as_view()),
    path('dashboard/insights', InsightsView.as_view()),
    path('dashboard/personalization', AnalysisView.as_view(kind='dashboard')),
    path('intelligence-reports/<uuid:request_id>', IntelligenceStatusView.as_view()),
    path("admin/dashboard", AdminDashboardView.as_view()),
]
