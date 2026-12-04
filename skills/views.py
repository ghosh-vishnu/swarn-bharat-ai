from django.db import transaction
from django.db.models import CharField, F, Q, Value
from django.utils import timezone
from drf_spectacular.utils import extend_schema
from rest_framework import mixins, serializers, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.generics import get_object_or_404
from rest_framework.response import Response

from ai_tutor.services import Conflict
from careers.models import CareerRole, IndustrySkill, RoleSkillMapping
from careers.serializers import SkillSerializer
from careers.views import ManagedCatalogueViewSet, visible_roles
from common.permissions import IsAcademyAdmin, IsContentReviewer
from knowledge.models import Subject, Topic, visible_topic_ids
from reporting.services import audit
from student_tools.course_services import available_lessons
from student_tools.models import Course

from .assessment_services import (
    expire_attempt,
    start_attempt,
    update_attempt,
    visible_assessments,
)
from .graph import lock_catalogue, validate_edge, visible_learning_mappings
from .models import (
    CareerSimulation,
    ReadinessPolicy,
    ReadinessProfile,
    ReadinessScore,
    SkillAssessment,
    SkillAttempt,
    SkillGapReport,
    SkillMapping,
    SkillQuestion,
    SkillRelationship,
)
from .reports import create_report
from .serializers import (
    AlternativesSerializer,
    ApprovalSerializer,
    CareerSimulationSerializer,
    ReadinessPolicySerializer,
    ReadinessProfileSerializer,
    ReadinessScoreInputSerializer,
    ReadinessScoreSerializer,
    RelationshipInputSerializer,
    RelationshipSerializer,
    RevocationSerializer,
    RoleReportInputSerializer,
    SkillAssessmentSerializer,
    SkillAttemptSaveSerializer,
    SkillAttemptSerializer,
    SkillAttemptStartSerializer,
    SkillEvidenceSerializer,
    SkillGapReportSerializer,
    SkillMappingInputSerializer,
    SkillMappingProjectionSerializer,
    SkillQuestionSerializer,
)


class SkillsViewSet(ManagedCatalogueViewSet):
    queryset = IndustrySkill.objects.all()
    serializer_class = SkillSerializer

    def get_permissions(self):
        if self.action == "relationships" and self.request.method == "POST":
            return [IsAcademyAdmin()]
        return super().get_permissions()

    def get_queryset(self):
        qs = super().get_queryset()
        if self.action == "list":
            if "dimension" in self.request.query_params:
                qs = qs.filter(
                    dimension=serializers.ChoiceField(
                        choices=IndustrySkill.Dimension.choices
                    ).run_validation(self.request.query_params["dimension"])
                )
            if "category" in self.request.query_params:
                qs = qs.filter(
                    category=serializers.CharField(max_length=100).run_validation(
                        self.request.query_params["category"]
                    )
                )
        return qs

    @extend_schema(methods=["GET"], responses=RelationshipSerializer(many=True))
    @extend_schema(
        methods=["POST"],
        request=RelationshipInputSerializer,
        responses=RelationshipSerializer,
    )
    @action(detail=True, methods=["get", "post"])
    @transaction.atomic
    def relationships(self, request, pk=None):
        if request.method == "GET":
            skill = self.get_object()
            rows = SkillRelationship.objects.filter(
                Q(skill=skill) | Q(kind="related", related_skill=skill),
                skill__is_active=True,
                related_skill__is_active=True,
            )
            return self.get_paginated_response(
                RelationshipSerializer(self.paginate_queryset(rows), many=True).data
            )
        lock_catalogue(self.request.user)
        skill = self.get_object()
        serializer = RelationshipInputSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        old = SkillRelationship.objects.filter(skill=skill, **data).first()
        if old:
            return Response(RelationshipSerializer(old).data)
        validate_edge(skill, data["related_skill"], data["kind"])
        row = SkillRelationship.objects.create(skill=skill, **data)
        audit(request.user, "skill_relationship.create", row)
        return Response(RelationshipSerializer(row).data, status=201)


def mapping_projection(row):
    if isinstance(row, RoleSkillMapping):
        kind, target = "role", row.role_id
    else:
        kind = next(
            kind
            for kind in ["subject", "topic", "course"]
            if getattr(row, kind + "_id")
        )
        target = getattr(row, kind + "_id")
    return {
        "id": row.pk,
        "skill": row.skill_id,
        "target_type": kind,
        "target_id": target,
        "required_level": row.required_level,
        "importance": row.importance,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
    }


class SkillMappingViewSet(mixins.ListModelMixin, viewsets.GenericViewSet):
    serializer_class = SkillMappingProjectionSerializer
    queryset = SkillMapping.objects.none()

    def get_permissions(self):
        return (
            [IsAcademyAdmin()] if self.action == "create" else super().get_permissions()
        )

    def get_queryset(self):
        admin = IsAcademyAdmin().has_permission(self.request, self)
        learning = SkillMapping.objects.all() if admin else visible_learning_mappings()
        roles = (
            RoleSkillMapping.objects.all()
            if admin
            else RoleSkillMapping.objects.filter(
                role__in=visible_roles(), skill__is_active=True
            )
        )
        for name in ["skill", "target_id"]:
            if name in self.request.query_params:
                value = serializers.UUIDField().run_validation(
                    self.request.query_params[name]
                )
                if name == "skill":
                    learning, roles = (
                        learning.filter(skill_id=value),
                        roles.filter(skill_id=value),
                    )
                else:
                    learning, roles = (
                        learning.filter(
                            Q(subject_id=value) | Q(topic_id=value) | Q(course_id=value)
                        ),
                        roles.filter(role_id=value),
                    )
        kinds = ["subject", "topic", "course", "role"]
        if "target_type" in self.request.query_params:
            kinds = [
                serializers.ChoiceField(choices=kinds).run_validation(
                    self.request.query_params["target_type"]
                )
            ]
        fields = [
            "id",
            "skill",
            "target_type",
            "target_id",
            "required_level",
            "importance",
            "created_at",
            "updated_at",
        ]
        projections = []
        for kind in kinds:
            source = (
                roles
                if kind == "role"
                else learning.filter(**{kind + "__isnull": False})
            )
            projections.append(
                source.order_by()
                .annotate(
                    target_type=Value(kind, output_field=CharField()),
                    target_id=F(kind + "_id"),
                )
                .values(*fields)
            )
        return projections[0].union(*projections[1:]).order_by("created_at", "id")

    @extend_schema(
        request=SkillMappingInputSerializer, responses=SkillMappingProjectionSerializer
    )
    @transaction.atomic
    def create(self, request):
        lock_catalogue(self.request.user)
        serializer = SkillMappingInputSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        kind, pk = data["target_type"], data["target_id"]
        if kind == "role":
            target = get_object_or_404(CareerRole, pk=pk)
        elif kind == "subject":
            target = get_object_or_404(Subject, pk=pk, is_active=True)
        elif kind == "topic":
            target = get_object_or_404(Topic, pk=pk, pk__in=visible_topic_ids())
        else:
            target = get_object_or_404(
                Course.objects.filter(
                    status="published",
                    subject__is_active=True,
                    lessons__in=available_lessons(),
                ).distinct(),
                pk=pk,
            )
        model = RoleSkillMapping if kind == "role" else SkillMapping
        row, created = model.objects.get_or_create(
            skill=data["skill"],
            **{kind: target},
            defaults={
                "required_level": data["required_level"],
                "importance": data["importance"],
            },
        )
        if not created and (
            row.required_level != data["required_level"]
            or row.importance != data["importance"]
        ):
            raise Conflict("This skill mapping exists with different requirements.")
        if created:
            audit(request.user, "skill_mapping.create", row)
        return Response(
            self.get_serializer(mapping_projection(row)).data,
            status=201 if created else 200,
        )


class SkillAssessmentViewSet(viewsets.ModelViewSet):
    queryset = SkillAssessment.objects.all()
    serializer_class = SkillAssessmentSerializer
    http_method_names = ["get", "post", "patch", "head", "options"]

    def get_permissions(self):
        if self.action in ["create", "partial_update", "publish", "archive", "revoke"]:
            return [IsContentReviewer()]
        return super().get_permissions()

    def get_queryset(self):
        qs = (
            SkillAssessment.objects.all()
            if IsContentReviewer().has_permission(self.request, self)
            else visible_assessments()
        )
        if "dimension" in self.request.query_params:
            qs = qs.filter(
                dimension=serializers.ChoiceField(
                    choices=IndustrySkill.Dimension.choices
                ).run_validation(self.request.query_params["dimension"])
            )
        return qs

    @transaction.atomic
    def perform_create(self, serializer):
        lock_catalogue(self.request.user)
        serializer.validated_data.pop("expected_updated_at", None)
        row = serializer.save(author=self.request.user)
        audit(self.request.user, "skill_assessment.create", row)

    @transaction.atomic
    def perform_update(self, serializer):
        lock_catalogue(self.request.user)
        row = SkillAssessment.objects.select_for_update().get(pk=serializer.instance.pk)
        if row.author_id != self.request.user.pk or row.status != "draft":
            raise PermissionDenied(
                "Only the author can edit a draft; published assessments are immutable."
            )
        expected = serializer.validated_data.pop("expected_updated_at", None)
        if expected and row.updated_at != expected:
            raise Conflict("Assessment changed; reload before editing.")
        if (
            "dimension" in serializer.validated_data
            and row.questions.exclude(
                skill__dimension=serializer.validated_data["dimension"]
            ).exists()
        ):
            raise ValidationError(
                "Remove incompatible draft questions before changing the dimension."
            )
        serializer.instance = row
        audit(self.request.user, "skill_assessment.update", serializer.save())

    @extend_schema(request=ApprovalSerializer, responses=SkillAssessmentSerializer)
    @action(detail=True, methods=["post"])
    @transaction.atomic
    def publish(self, request, pk=None):
        lock_catalogue(self.request.user)
        row = SkillAssessment.objects.select_for_update().get(pk=self.get_object().pk)
        data = ApprovalSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        if row.author_id == request.user.pk:
            raise PermissionDenied(
                "An independent content reviewer must publish this assessment."
            )
        if row.status != "draft" or row.revoked:
            raise Conflict("Only an unrevoked draft can be published.")
        if row.updated_at != data.validated_data["expected_updated_at"]:
            raise Conflict("Assessment changed; review the current draft.")
        questions = list(row.questions.select_related("skill"))
        if not 1 <= len(questions) <= 100 or any(
            not item.skill.is_active or item.skill.dimension != row.dimension
            for item in questions
        ):
            raise ValidationError(
                "Provide 1..100 questions mapped to active skills in this dimension."
            )
        row.status, row.reviewer, row.published_at = (
            "published",
            request.user,
            timezone.now(),
        )
        row.save(update_fields=["status", "reviewer", "published_at", "updated_at"])
        audit(request.user, "skill_assessment.publish", row)
        return Response(self.get_serializer(row).data)

    @extend_schema(request=None, responses=SkillAssessmentSerializer)
    @action(detail=True, methods=["post"])
    @transaction.atomic
    def archive(self, request, pk=None):
        lock_catalogue(self.request.user)
        row = SkillAssessment.objects.select_for_update().get(pk=self.get_object().pk)
        row.status = "archived"
        row.save(update_fields=["status", "updated_at"])
        audit(request.user, "skill_assessment.archive", row)
        return Response(self.get_serializer(row).data)

    @extend_schema(request=RevocationSerializer, responses=SkillAssessmentSerializer)
    @action(detail=True, methods=["post"])
    @transaction.atomic
    def revoke(self, request, pk=None):
        if not IsAcademyAdmin().has_permission(request, self):
            raise PermissionDenied("Only an admin may revoke assessment evidence.")
        lock_catalogue(self.request.user)
        row = SkillAssessment.objects.select_for_update().get(pk=self.get_object().pk)
        serializer = RevocationSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        row.revoked, row.revocation_reason = True, serializer.validated_data["reason"]
        row.save(update_fields=["revoked", "revocation_reason", "updated_at"])
        audit(
            request.user,
            "skill_assessment.revoke",
            row,
            {"reason": row.revocation_reason},
        )
        return Response(self.get_serializer(row).data)

    @extend_schema(
        request=SkillAttemptStartSerializer, responses=SkillAttemptSerializer
    )
    @action(detail=True, methods=["post"])
    def attempts(self, request, pk=None):
        # UUID validation and lookup happen in the service, including replay handling.
        pk = serializers.UUIDField().run_validation(pk)
        serializer = SkillAttemptStartSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        row = start_attempt(
            request.user,
            pk,
            serializer.validated_data["request_id"],
            serializer.validated_data.get("domain_id"),
        )
        return Response(SkillAttemptSerializer(row).data, status=201)


class SkillQuestionViewSet(viewsets.ModelViewSet):
    permission_classes = [IsContentReviewer]
    queryset = SkillQuestion.objects.select_related("assessment", "skill")
    serializer_class = SkillQuestionSerializer
    http_method_names = ["get", "post", "patch", "delete", "head", "options"]

    def get_queryset(self):
        qs = super().get_queryset()
        if "assessment" in self.request.query_params:
            qs = qs.filter(
                assessment_id=serializers.UUIDField().run_validation(
                    self.request.query_params["assessment"]
                )
            )
        return qs

    def editable_parent(self, pk):
        parent = get_object_or_404(SkillAssessment.objects.select_for_update(), pk=pk)
        if parent.author_id != self.request.user.pk or parent.status != "draft":
            raise PermissionDenied("Only the author can change questions in a draft.")
        return parent

    @transaction.atomic
    def perform_create(self, serializer):
        lock_catalogue(self.request.user)
        parent = self.editable_parent(serializer.validated_data["assessment"].pk)
        serializer.validated_data["assessment"] = parent
        serializer.validated_data["skill"].refresh_from_db()
        serializer.validate(serializer.validated_data)
        if parent.questions.count() >= 100:
            raise ValidationError("Maximum 100 questions per assessment.")
        row = serializer.save()
        parent.save(update_fields=["updated_at"])
        audit(self.request.user, "skill_question.create", row)

    @transaction.atomic
    def perform_update(self, serializer):
        lock_catalogue(self.request.user)
        row = SkillQuestion.objects.select_for_update().get(pk=serializer.instance.pk)
        parent = self.editable_parent(row.assessment_id)
        if serializer.validated_data.get("assessment", parent).pk != parent.pk:
            raise ValidationError("A question cannot move to another assessment.")
        serializer.instance = row
        serializer.validated_data["assessment"] = parent
        skill = serializer.validated_data.get("skill", row.skill)
        skill.refresh_from_db()
        serializer.validated_data["skill"] = skill
        serializer.validate(serializer.validated_data)
        audit(self.request.user, "skill_question.update", serializer.save())
        parent.save(update_fields=["updated_at"])

    @transaction.atomic
    def perform_destroy(self, instance):
        lock_catalogue(self.request.user)
        parent = self.editable_parent(instance.assessment_id)
        audit(self.request.user, "skill_question.delete", instance)
        instance.delete()
        parent.save(update_fields=["updated_at"])


class SkillAttemptViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = SkillAttempt.objects.none()
    serializer_class = SkillAttemptSerializer

    def get_queryset(self):
        return SkillAttempt.objects.filter(owner=self.request.user).select_related(
            "assessment"
        )

    def retrieve(self, request, *args, **kwargs):
        row = expire_attempt(request.user, self.get_object().pk)
        return Response(self.get_serializer(row).data)

    @extend_schema(request=SkillAttemptSaveSerializer, responses=SkillAttemptSerializer)
    @action(detail=True, methods=["patch"])
    def responses(self, request, pk=None):
        self.get_object()
        serializer = SkillAttemptSaveSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        row = update_attempt(request.user, pk, serializer.validated_data)
        return Response(self.get_serializer(row).data)

    @extend_schema(request=SkillAttemptSaveSerializer, responses=SkillAttemptSerializer)
    @action(detail=True, methods=["post"])
    def submit(self, request, pk=None):
        self.get_object()
        serializer = SkillAttemptSaveSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        row = update_attempt(request.user, pk, serializer.validated_data, submit=True)
        return Response(self.get_serializer(row).data)

    @action(detail=True, methods=["get"])
    def results(self, request, pk=None):
        row = expire_attempt(request.user, self.get_object().pk)
        if row.state != "submitted":
            raise Conflict("Results become available after submission or timer expiry.")
        return Response(self.get_serializer(row).data)


class ReadinessPolicyViewSet(viewsets.ModelViewSet):
    queryset = ReadinessPolicy.objects.all()
    serializer_class = ReadinessPolicySerializer
    http_method_names = ["get", "post", "patch", "head", "options"]

    def get_permissions(self):
        return (
            [IsAcademyAdmin()]
            if self.action in ["create", "partial_update", "approve", "retire"]
            else super().get_permissions()
        )

    def get_queryset(self):
        qs = super().get_queryset()
        return (
            qs
            if IsAcademyAdmin().has_permission(self.request, self)
            else qs.filter(status="approved")
        )

    @transaction.atomic
    def perform_create(self, serializer):
        lock_catalogue(self.request.user)
        serializer.validated_data.pop("expected_updated_at", None)
        row = serializer.save(author=self.request.user)
        audit(self.request.user, "readiness_policy.create", row)

    @transaction.atomic
    def perform_update(self, serializer):
        lock_catalogue(self.request.user)
        row = ReadinessPolicy.objects.select_for_update().get(pk=serializer.instance.pk)
        if row.author_id != self.request.user.pk or row.status != "draft":
            raise PermissionDenied(
                "Only the author can edit a draft policy. Create a new version for changes after approval."
            )
        expected = serializer.validated_data.pop("expected_updated_at", None)
        if expected and row.updated_at != expected:
            raise Conflict("Policy changed; reload before editing.")
        serializer.instance = row
        serializer.validate(serializer.validated_data)
        audit(self.request.user, "readiness_policy.update", serializer.save())

    @extend_schema(request=ApprovalSerializer, responses=ReadinessPolicySerializer)
    @action(detail=True, methods=["post"])
    @transaction.atomic
    def approve(self, request, pk=None):
        lock_catalogue(self.request.user)
        row = ReadinessPolicy.objects.select_for_update().get(pk=self.get_object().pk)
        data = ApprovalSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        if row.author_id == request.user.pk:
            raise PermissionDenied(
                "A different admin must approve the scoring rubric and evidence rules."
            )
        if (
            row.status != "draft"
            or row.updated_at != data.validated_data["expected_updated_at"]
        ):
            raise Conflict("Review the current draft before approval.")
        ReadinessPolicySerializer(instance=row).validate({})
        row.status, row.approver, row.approved_at = (
            "approved",
            request.user,
            timezone.now(),
        )
        row.save(update_fields=["status", "approver", "approved_at", "updated_at"])
        audit(request.user, "readiness_policy.approve", row)
        return Response(self.get_serializer(row).data)

    @extend_schema(request=None, responses=ReadinessPolicySerializer)
    @action(detail=True, methods=["post"])
    @transaction.atomic
    def retire(self, request, pk=None):
        lock_catalogue(self.request.user)
        row = ReadinessPolicy.objects.select_for_update().get(pk=self.get_object().pk)
        if row.status != "approved":
            raise Conflict("Only approved policies can be retired.")
        row.status = "retired"
        row.save(update_fields=["status", "updated_at"])
        audit(request.user, "readiness_policy.retire", row)
        return Response(self.get_serializer(row).data)


class ReadinessProfileViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = ReadinessProfile.objects.none()
    serializer_class = ReadinessProfileSerializer

    def get_queryset(self):
        return ReadinessProfile.objects.filter(owner=self.request.user)

    @transaction.atomic
    def create(self, request):
        lock_catalogue(self.request.user)
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        role = get_object_or_404(
            visible_roles(), pk=serializer.validated_data["role"].pk
        )
        row, created = ReadinessProfile.objects.get_or_create(
            owner=request.user, role=role
        )
        if created:
            audit(request.user, "readiness_profile.create", row)
        return Response(self.get_serializer(row).data, status=201 if created else 200)


class PrivateReportViewSet(viewsets.ReadOnlyModelViewSet):
    def get_queryset(self):
        return (
            self.queryset.filter(owner=self.request.user)
            .select_related("policy")
            .prefetch_related("evidence__attempt__assessment")
        )


class SkillGapReportViewSet(PrivateReportViewSet):
    queryset = SkillGapReport.objects.none()
    serializer_class = SkillGapReportSerializer

    @extend_schema(
        request=RoleReportInputSerializer, responses=SkillGapReportSerializer
    )
    def create(self, request):
        data = RoleReportInputSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        row = create_report(request.user, data.validated_data, "gap")
        return Response(self.get_serializer(row).data, status=201)

    def get_queryset(self):
        return (
            SkillGapReport.objects.filter(owner=self.request.user)
            .select_related("policy")
            .prefetch_related("evidence__attempt__assessment")
        )


class ReadinessScoreViewSet(PrivateReportViewSet):
    queryset = ReadinessScore.objects.none()
    serializer_class = ReadinessScoreSerializer

    def get_queryset(self):
        return (
            ReadinessScore.objects.filter(owner=self.request.user)
            .select_related("policy")
            .prefetch_related("evidence__attempt__assessment")
        )

    @extend_schema(
        request=ReadinessScoreInputSerializer, responses=ReadinessScoreSerializer
    )
    @action(detail=False, methods=["post"])
    def scores(self, request):
        data = ReadinessScoreInputSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        row = create_report(request.user, data.validated_data, "readiness")
        return Response(self.get_serializer(row).data, status=201)

    @extend_schema(responses=ReadinessScoreSerializer(many=True))
    @action(detail=False, methods=["get"])
    def history(self, request):
        return self.list(request)

    @extend_schema(responses=SkillEvidenceSerializer(many=True))
    @action(detail=True, methods=["get"])
    def evidence(self, request, pk=None):
        row = self.get_object()
        evidence = row.evidence.filter(owner=request.user).select_related(
            "attempt__assessment"
        )
        return self.get_paginated_response(
            SkillEvidenceSerializer(self.paginate_queryset(evidence), many=True).data
        )


class CareerSimulationViewSet(PrivateReportViewSet):
    queryset = CareerSimulation.objects.none()
    serializer_class = CareerSimulationSerializer

    def get_queryset(self):
        return (
            CareerSimulation.objects.filter(owner=self.request.user)
            .select_related("policy")
            .prefetch_related("evidence__attempt__assessment")
        )

    @extend_schema(
        request=RoleReportInputSerializer, responses=CareerSimulationSerializer
    )
    def create(self, request):
        data = RoleReportInputSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        row = create_report(request.user, data.validated_data, "simulation")
        return Response(self.get_serializer(row).data, status=201)

    @extend_schema(responses=AlternativesSerializer)
    @action(detail=True, methods=["get"])
    def alternatives(self, request, pk=None):
        row = self.get_object()
        return Response(
            {
                "method": "shared_skill_evidence_comparison_v1",
                "alternatives": row.alternatives,
                "limitations": [
                    "At most 50 roles sharing target skills are compared under the same approved rubric.",
                    "This is not a labor-market forecast or employment probability.",
                ],
            }
        )
