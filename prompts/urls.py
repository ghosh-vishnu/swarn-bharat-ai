from rest_framework.routers import SimpleRouter

from .views import PromptVersionViewSet, TemplateViewSet

router = SimpleRouter(trailing_slash=False)
router.register("admin/prompt-templates", TemplateViewSet, basename="prompt-template")
router.register(
    "admin/prompt-versions", PromptVersionViewSet, basename="prompt-version"
)
urlpatterns = router.urls
