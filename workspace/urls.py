from rest_framework.routers import SimpleRouter

from .views import StudyItemViewSet

router = SimpleRouter(trailing_slash=False)
router.register("workspace/items", StudyItemViewSet, basename="study-item")
urlpatterns = router.urls
