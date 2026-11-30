from rest_framework.routers import SimpleRouter

from .views import DocumentMonitorViewSet, DocumentViewSet

router = SimpleRouter(trailing_slash=False)
router.register("documents", DocumentViewSet, basename="document")
router.register("admin/documents", DocumentMonitorViewSet, basename="document-monitor")
urlpatterns = router.urls
