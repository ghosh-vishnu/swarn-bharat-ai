from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from drf_spectacular.utils import extend_schema
from rest_framework import serializers, viewsets
from rest_framework.decorators import action

from common.permissions import IsAcademyAdmin
from reporting.services import audit
from skills.serializers import SkillGapReportSerializer

from .models import (
    CareerCategory,
    CareerInterest,
    CareerRole,
    Industry,
    IndustrySkill,
    IndustryTrend,
    RoleSkillMapping,
)
from .serializers import (
    CategorySerializer,
    IndustrySerializer,
    InterestSerializer,
    MappingSerializer,
    RoleSerializer,
    RoleSkillSerializer,
    SkillSerializer,
    TrendSerializer,
)


def visible_roles():
    return CareerRole.objects.filter(
        is_active=True, category__is_active=True, industry__is_active=True
    )


class ManagedCatalogueViewSet(viewsets.ModelViewSet):
    http_method_names = ["get", "post", "patch", "head", "options"]

    def get_permissions(self):
        if self.action in ["create", "partial_update", "update"]:
            return [IsAcademyAdmin()]
        return super().get_permissions()

    def get_queryset(self):
        qs = self.queryset.all()
        if not IsAcademyAdmin().has_permission(self.request, self):
            if qs.model is CareerRole:
                qs = qs.filter(pk__in=visible_roles())
            elif qs.model is RoleSkillMapping:
                qs = qs.filter(role__in=visible_roles(), skill__is_active=True)
            else:
                qs = qs.filter(is_active=True)
        if self.action == "list":
            model_fields = {field.name: field for field in qs.model._meta.fields}
            if "is_active" in self.request.query_params and "is_active" in model_fields:
                qs = qs.filter(
                    is_active=serializers.BooleanField().run_validation(
                        self.request.query_params["is_active"]
                    )
                )
            for key in ["kind", "direction", "region"]:
                if key in self.request.query_params and key in model_fields:
                    field = model_fields[key]
                    validator = (
                        serializers.ChoiceField(choices=field.choices)
                        if field.choices
                        else serializers.CharField(max_length=field.max_length)
                    )
                    qs = qs.filter(
                        **{
                            key: validator.run_validation(
                                self.request.query_params[key]
                            )
                        }
                    )
            for key in ["industry", "category", "role", "skill"]:
                if key in self.request.query_params and any(
                    f.name == key for f in qs.model._meta.fields
                ):
                    value = serializers.UUIDField().run_validation(
                        self.request.query_params[key]
                    )
                    qs = qs.filter(**{key: value})
            if "q" in self.request.query_params and hasattr(qs.model, "name"):
                query = serializers.CharField(max_length=200).run_validation(
                    self.request.query_params["q"]
                )
                qs = qs.filter(
                    Q(name__icontains=query) | Q(description__icontains=query)
                )
        return qs

    @transaction.atomic
    def perform_create(self, serializer):
        from skills.graph import lock_catalogue
        lock_catalogue(self.request.user)
        row = serializer.save()
        audit(self.request.user, "catalogue.create", row)

    @transaction.atomic
    def perform_update(self, serializer):
        from skills.graph import lock_catalogue
        lock_catalogue(self.request.user)
        # Serialize competing edits and revalidate against the locked current row.
        row = self.queryset.select_for_update().get(pk=serializer.instance.pk)
        serializer.instance = row
        serializer.validated_data.update(serializer.validate(serializer.validated_data))
        row = serializer.save()
        audit(self.request.user, "catalogue.update", row)


class CategoryViewSet(ManagedCatalogueViewSet):
    queryset = CareerCategory.objects.all()
    serializer_class = CategorySerializer


class IndustryViewSet(ManagedCatalogueViewSet):
    queryset = Industry.objects.all()
    serializer_class = IndustrySerializer


class SkillViewSet(ManagedCatalogueViewSet):
    queryset = IndustrySkill.objects.all()
    serializer_class = SkillSerializer


class RoleViewSet(ManagedCatalogueViewSet):
    queryset = CareerRole.objects.all()
    serializer_class = RoleSerializer

    @extend_schema(responses=SkillGapReportSerializer(many=True))
    @action(detail=True, methods=['get'], url_path='skill-gaps')
    def skill_gaps(self, request, pk=None):
        from skills.models import SkillGapReport
        from skills.serializers import SkillGapReportSerializer
        role = self.get_object()
        rows = SkillGapReport.objects.filter(owner=request.user, role=role).select_related('policy').prefetch_related('evidence__attempt__assessment')
        return self.get_paginated_response(SkillGapReportSerializer(self.paginate_queryset(rows), many=True).data)

    @extend_schema(responses=RoleSkillSerializer(many=True))
    @action(detail=True, methods=["get"])
    def skills(self, request, pk=None):
        role = self.get_object()
        rows = role.skill_mappings.filter(skill__is_active=True).select_related("skill")
        page = self.paginate_queryset(rows)
        data = RoleSkillSerializer(page, many=True).data
        return self.get_paginated_response(data)


class MappingViewSet(ManagedCatalogueViewSet):
    queryset = RoleSkillMapping.objects.all()
    serializer_class = MappingSerializer


class TrendViewSet(ManagedCatalogueViewSet):
    queryset = IndustryTrend.objects.all()
    serializer_class = TrendSerializer

    def get_queryset(self):
        qs = super().get_queryset()
        if not IsAcademyAdmin().has_permission(self.request, self):
            qs = (
                qs.filter(
                    industry__is_active=True,
                    observed_on__lte=timezone.localdate(),
                    expires_on__gte=timezone.localdate(),
                )
                .filter(Q(role__isnull=True) | Q(role__in=visible_roles()))
                .filter(Q(skill__isnull=True) | Q(skill__is_active=True))
            )
        return qs


class InterestViewSet(viewsets.ModelViewSet):
    queryset = CareerInterest.objects.none()
    serializer_class = InterestSerializer
    http_method_names = ["get", "post", "delete", "head", "options"]

    def get_queryset(self):
        return CareerInterest.objects.filter(owner=self.request.user)

    @transaction.atomic
    def perform_create(self, serializer):
        from coursework.services import lock_user

        lock_user(self.request.user)
        row, _ = CareerInterest.objects.get_or_create(
            owner=self.request.user, role=serializer.validated_data["role"]
        )
        serializer.instance = row
