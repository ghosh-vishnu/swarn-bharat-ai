from django.urls import path
from rest_framework.routers import SimpleRouter

from .views import (
    AdminDashboardView,
    AuditViewSet,
    DashboardView,
    PolicyViewSet,
    ProgressView,
)

router = SimpleRouter(trailing_slash=False)
router.register("admin/audit-logs", AuditViewSet, basename="audit")
router.register("admin/learning-policies", PolicyViewSet, basename="learning-policy")
urlpatterns = router.urls + [
    path("progress", ProgressView.as_view()),
    path("dashboard", DashboardView.as_view()),
    path("admin/dashboard", AdminDashboardView.as_view()),
]
