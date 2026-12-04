from rest_framework.routers import SimpleRouter

from .views import StudyItemViewSet
from .notes_views import NoteViewSet

router = SimpleRouter(trailing_slash=False)
router.register("workspace/items", StudyItemViewSet, basename="study-item")
router.register('notes', NoteViewSet, basename='note')
urlpatterns = router.urls
