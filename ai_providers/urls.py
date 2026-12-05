from rest_framework.routers import SimpleRouter

from .views import ModelViewSet, ProviderViewSet, RouteViewSet
from .evaluations import EvaluationRunViewSet, EvaluationSuiteViewSet

router = SimpleRouter(trailing_slash=False)
router.register("admin/ai-providers", ProviderViewSet, basename="ai-provider")
router.register("admin/ai-models", ModelViewSet, basename="ai-model")
router.register("admin/ai-routes", RouteViewSet, basename="ai-route")
router.register("admin/ai-evaluation-suites", EvaluationSuiteViewSet, basename="ai-evaluation-suite")
router.register("admin/ai-evaluations", EvaluationRunViewSet, basename="ai-evaluation")
urlpatterns = router.urls
