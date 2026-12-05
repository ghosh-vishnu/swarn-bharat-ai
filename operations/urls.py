from django.urls import path
from rest_framework.routers import SimpleRouter

from .admin_api import (
    AdminUserViewSet,
    PermissionViewSet,
    PlatformSettingsView,
    RoleViewSet,
)
from .backup_api import BackupViewSet
from .monitoring import AlertViewSet, HealthView, MetricsView, SecurityEventViewSet

router = SimpleRouter(trailing_slash=False)
router.register("admin/users", AdminUserViewSet, basename="admin-user")
router.register("admin/roles", RoleViewSet, basename="admin-role")
router.register("admin/permissions", PermissionViewSet, basename="admin-permission")
router.register(
    "admin/security-events", SecurityEventViewSet, basename="security-event"
)
router.register("admin/alerts", AlertViewSet, basename="operational-alert")
router.register("admin/backups", BackupViewSet, basename="database-backup")
urlpatterns = router.urls + [
    path("admin/settings", PlatformSettingsView.as_view()),
    path("admin/health", HealthView.as_view()),
    path("admin/metrics", MetricsView.as_view()),
]
