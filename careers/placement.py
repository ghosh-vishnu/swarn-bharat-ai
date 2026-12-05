from django.db import transaction
from django.utils import timezone
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema
from rest_framework import serializers, viewsets
from rest_framework.decorators import action
from rest_framework.generics import get_object_or_404
from rest_framework.response import Response
from rest_framework.views import APIView

from skills.graph import learning_recommendations, lock_catalogue
from skills.models import ReadinessScore, SkillGapReport
from skills.serializers import ReadinessScoreSerializer, SkillGapReportSerializer

from .models import Industry, IndustryTrend
from .serializers import IndustrySerializer, RoleSerializer, TrendSerializer
from .views import visible_roles


class PlacementQuerySerializer(serializers.Serializer):
    industry_id = serializers.UUIDField(required=False)
    role_id = serializers.UUIDField(required=False)
    q = serializers.CharField(max_length=200, required=False)


class PlacementRoleViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = RoleSerializer
    queryset = visible_roles()

    def get_queryset(self):
        s = PlacementQuerySerializer(data=self.request.query_params)
        s.is_valid(raise_exception=True)
        qs = visible_roles().select_related("industry", "category")
        if s.validated_data.get("industry_id"):
            qs = qs.filter(industry_id=s.validated_data["industry_id"])
        if s.validated_data.get("q"):
            qs = qs.filter(name__icontains=s.validated_data["q"])
        return qs

    @extend_schema(responses=OpenApiTypes.OBJECT)
    @action(detail=True, methods=["get"])
    def requirements(self, request, pk=None):
        role = self.get_object()
        requirements = [
            {
                "skill_id": str(row.skill_id),
                "skill_name": row.skill.name,
                "dimension": row.skill.dimension,
                "required_level": row.required_level,
                "importance": row.importance,
                "requirement": row.requirement,
            }
            for row in role.skill_mappings.filter(skill__is_active=True).select_related(
                "skill"
            )
        ]
        return Response(
            {
                "role": RoleSerializer(role).data,
                "skills": requirements,
                "preparation_resources": learning_recommendations(
                    [item["skill_id"] for item in requirements]
                ),
                "limitations": [
                    "Admin-maintained role requirements; not a live job listing or hiring promise."
                ],
            }
        )


class PlacementInsightsView(APIView):
    serializer_class = PlacementQuerySerializer

    @extend_schema(parameters=[PlacementQuerySerializer], responses=OpenApiTypes.OBJECT)
    def get(self, request):
        s = PlacementQuerySerializer(data=request.query_params)
        s.is_valid(raise_exception=True)
        industries = Industry.objects.filter(is_active=True)
        trends = IndustryTrend.objects.filter(
            is_active=True,
            industry__is_active=True,
            observed_on__lte=timezone.localdate(),
            expires_on__gte=timezone.localdate(),
        )
        if s.validated_data.get("industry_id"):
            industry = get_object_or_404(industries, pk=s.validated_data["industry_id"])
            industries, trends = (
                industries.filter(pk=industry.pk),
                trends.filter(industry=industry),
            )
        # An inactive role/skill must not become discoverable through a trend.
        from django.db.models import Q

        trends = trends.filter(
            Q(role__isnull=True) | Q(role__in=visible_roles())
        ).filter(Q(skill__isnull=True) | Q(skill__is_active=True))
        return Response(
            {
                "industries": IndustrySerializer(industries[:100], many=True).data,
                "trends": TrendSerializer(trends[:100], many=True).data,
                "limitations": [
                    "Only curated, sourced and unexpired industry observations are shown.",
                    "No live placement outcomes, vacancies or salary statistics are inferred.",
                ],
            }
        )


class PlacementReportsView(APIView):
    serializer_class = PlacementQuerySerializer

    @extend_schema(parameters=[PlacementQuerySerializer], responses=OpenApiTypes.OBJECT)
    @transaction.atomic
    def get(self, request):
        lock_catalogue(request.user)
        s = PlacementQuerySerializer(data=request.query_params)
        s.is_valid(raise_exception=True)
        gaps = SkillGapReport.objects.filter(
            owner=request.user, role__in=visible_roles()
        ).select_related("role", "policy")
        scores = ReadinessScore.objects.filter(
            owner=request.user, profile__role__in=visible_roles()
        ).select_related("profile__role", "policy")
        if s.validated_data.get("role_id"):
            get_object_or_404(visible_roles(), pk=s.validated_data["role_id"])
            gaps = gaps.filter(role_id=s.validated_data["role_id"])
            scores = scores.filter(profile__role_id=s.validated_data["role_id"])
        if s.validated_data.get("industry_id"):
            gaps = gaps.filter(role__industry_id=s.validated_data["industry_id"])
            scores = scores.filter(
                profile__role__industry_id=s.validated_data["industry_id"]
            )
        return Response(
            {
                "skill_gap_reports": SkillGapReportSerializer(
                    gaps[:50], many=True
                ).data,
                "readiness_reports": ReadinessScoreSerializer(
                    scores[:50], many=True
                ).data,
                "limitations": [
                    "Private historical educational reports; check evidence_status for revocation, expiry and changed role requirements.",
                    "Scores are not employment probabilities or verified placement outcomes.",
                ],
            }
        )
