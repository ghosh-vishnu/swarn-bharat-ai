from django.urls import path
from rest_framework.routers import SimpleRouter

from .views import (
    CodingQuestionAdminViewSet,
    CodingQuestionViewSet,
    CodingSubmissionViewSet,
    ExecutionViewSet,
    RuntimeView,
)

router = SimpleRouter(trailing_slash=False)
router.register("coding/questions", CodingQuestionViewSet, basename="coding-question")
router.register("coding/executions", ExecutionViewSet, basename="coding-execution")
router.register(
    "coding/submissions", CodingSubmissionViewSet, basename="coding-submission"
)
router.register(
    "admin/coding-questions",
    CodingQuestionAdminViewSet,
    basename="coding-question-admin",
)
urlpatterns = [path("coding/runtimes", RuntimeView.as_view())] + router.urls
