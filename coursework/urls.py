from rest_framework.routers import SimpleRouter

from .views import (
    AssignmentViewSet,
    ProjectSubmissionViewSet,
    ProjectViewSet,
    SubmissionViewSet,
)

router = SimpleRouter(trailing_slash=False)
router.register("assignments", AssignmentViewSet, basename="assignment")
router.register("projects", ProjectViewSet, basename="project")
router.register("submissions", SubmissionViewSet, basename="submission")
router.register(
    "project-submissions", ProjectSubmissionViewSet, basename="project-submission"
)
urlpatterns = router.urls
