from rest_framework.routers import SimpleRouter

from .views import (
    AssessmentViewSet,
    ExerciseViewSet,
    HistoryViewSet,
    InterviewViewSet,
    PracticeViewSet,
)

router = SimpleRouter(trailing_slash=False)
router.register(
    "communication/exercises", ExerciseViewSet, basename="communication-exercise"
)
router.register(
    "communication/practices", PracticeViewSet, basename="communication-practice"
)
router.register(
    "communication/assessments", AssessmentViewSet, basename="communication-assessment"
)
router.register(
    "communication/history", HistoryViewSet, basename="communication-history"
)
router.register("interview/sessions", InterviewViewSet, basename="interview-session")
urlpatterns = router.urls
