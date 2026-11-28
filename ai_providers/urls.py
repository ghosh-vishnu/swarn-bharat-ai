from rest_framework.routers import SimpleRouter

from .views import ModelViewSet, ProviderViewSet, RouteViewSet

router = SimpleRouter(trailing_slash=False)
router.register("admin/ai-providers", ProviderViewSet, basename="ai-provider")
router.register("admin/ai-models", ModelViewSet, basename="ai-model")
router.register("admin/ai-routes", RouteViewSet, basename="ai-route")
urlpatterns = router.urls
