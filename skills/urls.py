from rest_framework.routers import SimpleRouter

from .views import (
    CareerSimulationViewSet,
    ReadinessPolicyViewSet,
    ReadinessProfileViewSet,
    ReadinessScoreViewSet,
    SkillAssessmentViewSet,
    SkillAttemptViewSet,
    SkillGapReportViewSet,
    SkillMappingViewSet,
    SkillQuestionViewSet,
    SkillsViewSet,
)

router = SimpleRouter(trailing_slash=False)
for prefix, view, name in [
    ("skills", SkillsViewSet, "skill"),
    ("skill-mappings", SkillMappingViewSet, "skill-mapping"),
    ("skill-assessments", SkillAssessmentViewSet, "skill-assessment"),
    ("admin/skill-questions", SkillQuestionViewSet, "skill-question"),
    ("skill-attempts", SkillAttemptViewSet, "skill-attempt"),
    ("readiness-policies", ReadinessPolicyViewSet, "readiness-policy"),
    ("readiness-profiles", ReadinessProfileViewSet, "readiness-profile"),
    ("skill-gap-reports", SkillGapReportViewSet, "skill-gap-report"),
    ("readiness", ReadinessScoreViewSet, "readiness"),
    ("career-simulations", CareerSimulationViewSet, "career-simulation"),
]:
    router.register(prefix, view, basename=name)
urlpatterns = router.urls
