from django.urls import path
from rest_framework.routers import SimpleRouter

from .faculty import (
    CohortReadinessView,
    FacultyCohortViewSet,
    FacultyDashboardView,
    FacultyFeedbackViewSet,
    FacultyStudentViewSet,
)
from .views import (
    CohortMembershipViewSet,
    CohortViewSet,
    DepartmentViewSet,
    InstitutionViewSet,
    MembershipViewSet,
    ProgramViewSet,
    TermViewSet,
)

router = SimpleRouter(trailing_slash=False)
router.register("institutions", InstitutionViewSet, basename="institution")
for prefix, view in [
    ("departments", DepartmentViewSet),
    ("programs", ProgramViewSet),
    ("terms", TermViewSet),
    ("cohorts", CohortViewSet),
]:
    router.register(
        r"institutions/(?P<institution_pk>[^/.]+)/" + prefix,
        view,
        basename="institution-" + prefix,
    )
router.register(
    "institution-memberships", MembershipViewSet, basename="institution-membership"
)
router.register(
    "cohort-memberships", CohortMembershipViewSet, basename="cohort-membership"
)
router.register("faculty/cohorts", FacultyCohortViewSet, basename="faculty-cohort")
router.register("faculty/students", FacultyStudentViewSet, basename="faculty-student")
router.register("faculty/feedback", FacultyFeedbackViewSet, basename="faculty-feedback")
urlpatterns = router.urls + [
    path("faculty/dashboard", FacultyDashboardView.as_view()),
    path(
        "institutions/<uuid:institution_id>/cohorts/<uuid:cohort_id>/readiness",
        CohortReadinessView.as_view(),
    ),
    path("cohorts/<uuid:cohort_id>/skill-gaps", CohortReadinessView.as_view()),
    path("cohorts/<uuid:cohort_id>/reports", CohortReadinessView.as_view()),
]
