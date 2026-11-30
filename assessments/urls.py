from rest_framework.routers import SimpleRouter

from .views import (
    AssessmentAdminViewSet,
    AssessmentViewSet,
    AttemptViewSet,
    PracticeHistoryViewSet,
    QuestionAdminViewSet,
    QuestionViewSet,
)

router = SimpleRouter(trailing_slash=False)
router.register("questions", QuestionViewSet, basename="question")
router.register("admin/questions", QuestionAdminViewSet, basename="question-admin")
router.register("quizzes", AssessmentViewSet, basename="quiz")
router.register(
    "admin/assessments", AssessmentAdminViewSet, basename="assessment-admin"
)
router.register("tests", AttemptViewSet, basename="attempt")
router.register("practice-history", PracticeHistoryViewSet, basename="practice-history")
urlpatterns = router.urls
