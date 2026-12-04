from django.urls import path
from rest_framework.routers import SimpleRouter

from .views import (
    LearningPathViewSet,
    PassportEvidenceViewSet,
    PassportViewSet,
    SharedPassportView,
)

router = SimpleRouter(trailing_slash=False)
router.register("learning-paths", LearningPathViewSet, basename="learning-path")
router.register("skill-passports", PassportViewSet, basename="skill-passport")
router.register("skill-evidence", PassportEvidenceViewSet, basename="passport-evidence")
urlpatterns = router.urls + [
    path("shared/skill-passports/<str:token>", SharedPassportView.as_view())
]
