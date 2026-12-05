from django.urls import path
from rest_framework.routers import SimpleRouter

from careers.placement import (
    PlacementInsightsView,
    PlacementReportsView,
    PlacementRoleViewSet,
)

from .curriculum import CurriculumViewSet
from .interventions import InterventionViewSet
from .reports import (
    BenchmarkView,
    DepartmentReportView,
    InstitutionReportView,
    ReportExportView,
)

router = SimpleRouter(trailing_slash=False)
router.register("curricula", CurriculumViewSet, basename="curriculum")
router.register("interventions", InterventionViewSet, basename="intervention")
router.register("placement/roles", PlacementRoleViewSet, basename="placement-role")
urlpatterns = router.urls + [
    path("institution-reports", InstitutionReportView.as_view()),
    path("department-reports", DepartmentReportView.as_view()),
    path("benchmarks", BenchmarkView.as_view()),
    path("reports/<uuid:report_id>/export", ReportExportView.as_view()),
    path("placement/insights", PlacementInsightsView.as_view()),
    path("placement/reports", PlacementReportsView.as_view()),
]
