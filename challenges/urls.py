from rest_framework.routers import SimpleRouter

from .views import ChallengeSubmissionViewSet, ChallengeViewSet

router = SimpleRouter(trailing_slash=False)
router.register("challenges", ChallengeViewSet, basename="challenge")
router.register(
    "challenge-submissions", ChallengeSubmissionViewSet, basename="challenge-submission"
)
urlpatterns = router.urls
