from django.db import transaction
from django.db.models import Q
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema
from rest_framework import serializers, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.generics import get_object_or_404
from rest_framework.response import Response

from ai_tutor.services import Conflict
from careers.models import IndustrySkill
from careers.views import visible_roles
from coursework.services import fingerprint
from knowledge.models import Topic, visible_topic_ids
from reporting.services import audit
from skills.graph import learning_recommendations, lock_catalogue
from student_tools.models import Course

from .access import active_memberships, staff_cohorts
from .models import Curriculum, CurriculumReview, CurriculumSkillMapping, Program, Term


def staff_programs(user):
    admins = (
        active_memberships(user)
        .filter(role="institution_admin")
        .values("institution_id")
    )
    return (
        Program.objects.filter(
            is_active=True, department__is_active=True, institution__status="active"
        )
        .filter(
            Q(institution_id__in=admins)
            | Q(pk__in=staff_cohorts(user).values("program_id"))
        )
        .distinct()
    )


class CurriculumCreateSerializer(serializers.Serializer):
    program_id = serializers.UUIDField()
    term_id = serializers.UUIDField()
    title = serializers.CharField(max_length=200)
    version = serializers.IntegerField(min_value=1)


class MappingInputSerializer(serializers.Serializer):
    skill_id = serializers.UUIDField()
    subject_id = serializers.UUIDField(required=False)
    topic_id = serializers.UUIDField(required=False)
    course_id = serializers.UUIDField(required=False)
    level = serializers.ChoiceField(choices=["beginner", "intermediate", "advanced"])
    rationale = serializers.CharField(max_length=5000)

    def validate(self, attrs):
        if sum(key in attrs for key in ["subject_id", "topic_id", "course_id"]) != 1:
            raise ValidationError("Provide exactly one subject, topic or course.")
        return attrs


class MappingsInputSerializer(serializers.Serializer):
    revision = serializers.IntegerField(min_value=1)
    mappings = MappingInputSerializer(many=True, allow_empty=False, max_length=200)


class CurriculumReviewInputSerializer(serializers.Serializer):
    request_id = serializers.UUIDField()
    revision = serializers.IntegerField(min_value=1)
    decision = serializers.ChoiceField(choices=["submit", "approve", "reject"])
    reason = serializers.CharField(max_length=5000)


class CurriculumGapQuerySerializer(serializers.Serializer):
    role_id = serializers.UUIDField()


class CurriculumSerializer(serializers.ModelSerializer):
    mappings = serializers.SerializerMethodField()
    reviews = serializers.SerializerMethodField()

    class Meta:
        model = Curriculum
        fields = [
            "id",
            "program",
            "term",
            "author",
            "title",
            "version",
            "revision",
            "status",
            "mappings",
            "reviews",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields

    def get_mappings(self, obj) -> list[dict]:
        return list(
            obj.skill_mappings.values(
                "id",
                "skill_id",
                "subject_id",
                "topic_id",
                "course_id",
                "level",
                "rationale",
            )
        )

    def get_reviews(self, obj) -> list[dict]:
        return list(
            obj.reviews.values(
                "id", "actor_id", "revision", "decision", "reason", "created_at"
            )
        )


def mapping_snapshot(row):
    return [
        {
            **item,
            "id": str(item["id"]),
            "skill_id": str(item["skill_id"]),
            **{
                key: str(item[key]) if item[key] else None
                for key in ["subject_id", "topic_id", "course_id"]
            },
        }
        for item in row.skill_mappings.values(
            "id",
            "skill_id",
            "subject_id",
            "topic_id",
            "course_id",
            "level",
            "rationale",
        )
    ]


def resource_available(mapping, program):
    subjects = program.subjects.filter(is_active=True)
    if mapping.subject_id:
        return subjects.filter(pk=mapping.subject_id).exists()
    if mapping.topic_id:
        return Topic.objects.filter(
            pk__in=visible_topic_ids(), pk=mapping.topic_id, subject__in=subjects
        ).exists()
    from student_tools.course_services import available_lessons

    return Course.objects.filter(
        pk=mapping.course_id,
        subject__in=subjects,
        status="published",
        lessons__in=available_lessons(),
    ).exists()


class CurriculumViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = Curriculum.objects.none()
    serializer_class = CurriculumSerializer

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):
            return self.queryset
        return Curriculum.objects.filter(
            program__in=staff_programs(self.request.user), term__is_active=True
        ).select_related("program", "term")

    @extend_schema(request=CurriculumCreateSerializer, responses=CurriculumSerializer)
    @transaction.atomic
    def create(self, request):
        lock_catalogue(request.user)
        s = CurriculumCreateSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        values = s.validated_data
        program = get_object_or_404(
            staff_programs(request.user), pk=values["program_id"]
        )
        term = get_object_or_404(
            Term, pk=values["term_id"], institution=program.institution, is_active=True
        )
        row = Curriculum.objects.create(
            program=program,
            term=term,
            author=request.user,
            title=values["title"],
            version=values["version"],
        )
        audit(request.user, "curriculum.create", row)
        return Response(self.get_serializer(row).data, status=201)

    @extend_schema(request=MappingsInputSerializer, responses=CurriculumSerializer)
    @action(detail=True, methods=["post"], url_path="skill-mappings")
    @transaction.atomic
    def mappings(self, request, pk=None):
        lock_catalogue(request.user)
        row = self.get_object()
        s = MappingsInputSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        if row.status in ["approved", "review"]:
            raise Conflict(
                "Approved or submitted curricula are immutable; create a new version or reject the review first."
            )
        if row.revision != s.validated_data["revision"]:
            raise Conflict("Curriculum changed; reload its revision.")
        pending, seen = [], set()
        for values in s.validated_data["mappings"]:
            values = dict(values)
            skill = get_object_or_404(
                IndustrySkill, pk=values.pop("skill_id"), is_active=True
            )
            candidate = CurriculumSkillMapping(curriculum=row, skill=skill, **values)
            key = (
                skill.pk,
                candidate.subject_id,
                candidate.topic_id,
                candidate.course_id,
            )
            if key in seen:
                raise ValidationError("Duplicate skill/resource mapping.")
            seen.add(key)
            if not resource_available(candidate, row.program):
                raise ValidationError(
                    "Resources must be available and belong to the curriculum program's subjects."
                )
            pending.append(candidate)
        row.skill_mappings.all().delete()
        CurriculumSkillMapping.objects.bulk_create(pending)
        row.revision += 1
        row.status = "draft"
        row.save(update_fields=["revision", "status", "updated_at"])
        audit(
            request.user, "curriculum.mappings.replace", row, {"revision": row.revision}
        )
        return Response(self.get_serializer(row).data)

    @extend_schema(
        request=CurriculumReviewInputSerializer, responses=CurriculumSerializer
    )
    @action(detail=True, methods=["post"])
    @transaction.atomic
    def reviews(self, request, pk=None):
        lock_catalogue(request.user)
        row = self.get_object()
        s = CurriculumReviewInputSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        values = s.validated_data
        signature = fingerprint({"curriculum_id": row.pk, **values})
        old = CurriculumReview.objects.filter(
            actor=request.user, request_id=values["request_id"]
        ).first()
        if old:
            if old.payload_hash != signature:
                raise Conflict("Review request key was used for another decision.")
            return Response(self.get_serializer(row).data)
        if row.revision != values["revision"]:
            raise Conflict("Curriculum revision changed.")
        decision = values["decision"]
        if decision == "submit":
            if (
                row.status not in ["draft", "rejected"]
                or not row.skill_mappings.exists()
            ):
                raise Conflict("A populated draft curriculum is required.")
            row.status = "review"
        else:
            if row.author_id == request.user.pk:
                raise PermissionDenied(
                    "An independent assigned faculty reviewer is required."
                )
            if row.status != "review":
                raise Conflict("Curriculum is not awaiting review.")
            row.status = "approved" if decision == "approve" else "rejected"
        if any(
            not item.skill.is_active or not resource_available(item, row.program)
            for item in row.skill_mappings.select_related("skill")
        ):
            raise ValidationError(
                "Curriculum has retired skills or unavailable resources."
            )
        CurriculumReview.objects.create(
            curriculum=row,
            actor=request.user,
            request_id=values["request_id"],
            payload_hash=signature,
            revision=row.revision,
            decision=decision,
            reason=values["reason"],
            snapshot={"mappings": mapping_snapshot(row)},
        )
        row.save(update_fields=["status", "updated_at"])
        audit(request.user, "curriculum.review", row, {"decision": decision})
        return Response(self.get_serializer(row).data)

    @extend_schema(
        parameters=[CurriculumGapQuerySerializer], responses=OpenApiTypes.OBJECT
    )
    @action(detail=True, methods=["get"], url_path="industry-gaps")
    def gaps(self, request, pk=None):
        row = self.get_object()
        role_id = serializers.UUIDField().run_validation(
            request.query_params.get("role_id")
        )
        role = get_object_or_404(visible_roles(), pk=role_id)
        ranks = {"beginner": 1, "intermediate": 2, "advanced": 3}
        coverage = {}
        for mapping in row.skill_mappings.select_related("skill"):
            if mapping.skill.is_active and resource_available(mapping, row.program):
                key = str(mapping.skill_id)
                coverage[key] = max(coverage.get(key, 0), ranks[mapping.level])
        gaps = []
        for requirement in role.skill_mappings.filter(
            skill__is_active=True
        ).select_related("skill"):
            level = coverage.get(str(requirement.skill_id), 0)
            gaps.append(
                {
                    "skill_id": str(requirement.skill_id),
                    "skill_name": requirement.skill.name,
                    "required_level": requirement.required_level,
                    "covered_level": next(
                        (k for k, v in ranks.items() if v == level), None
                    ),
                    "importance": requirement.importance,
                    "status": "missing"
                    if not level
                    else "below_target"
                    if level < ranks[requirement.required_level]
                    else "covered",
                }
            )
        resources = learning_recommendations(
            [item["skill_id"] for item in gaps if item["status"] != "covered"]
        )
        return Response(
            {
                "curriculum_id": str(row.pk),
                "revision": row.revision,
                "approved": row.status == "approved",
                "role_id": str(role.pk),
                "skills": gaps,
                "recommendations": resources,
                "limitations": [
                    "Mapped curriculum coverage is not evidence of student proficiency.",
                    "Draft mappings are provisional until independently approved.",
                ],
            }
        )
