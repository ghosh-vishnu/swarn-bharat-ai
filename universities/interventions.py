from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema
from rest_framework import serializers, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.generics import get_object_or_404
from rest_framework.response import Response

from ai_tutor.services import Conflict
from coursework.services import fingerprint
from reporting.services import audit
from skills.graph import lock_catalogue

from .access import scoped_student, staff_cohorts, student_enrollments
from .models import (
    CohortMembership,
    InstitutionMembership,
    Intervention,
    InterventionEvent,
)


class InterventionCreateSerializer(serializers.Serializer):
    request_id = serializers.UUIDField()
    cohort_id = serializers.UUIDField()
    student_id = serializers.UUIDField()
    title = serializers.CharField(max_length=200)
    concern = serializers.CharField(max_length=10000)
    action_plan = serializers.CharField(max_length=10000)
    follow_up_on = serializers.DateField()


class CandidateQuerySerializer(serializers.Serializer):
    cohort_id = serializers.UUIDField()
    max_score_percent = serializers.IntegerField(min_value=0, max_value=100, default=60)


class EventInputSerializer(serializers.Serializer):
    request_id = serializers.UUIDField()
    revision = serializers.IntegerField(min_value=1)


class InterventionUpdateSerializer(EventInputSerializer):
    status = serializers.ChoiceField(
        choices=["open", "in_progress", "resolved", "cancelled"], required=False
    )
    action_plan = serializers.CharField(max_length=10000, required=False)
    follow_up_on = serializers.DateField(required=False)
    outcome = serializers.CharField(max_length=10000, required=False)


class FollowUpInputSerializer(EventInputSerializer):
    notes = serializers.CharField(max_length=10000)
    activity = serializers.ChoiceField(
        choices=["mentoring", "remedial_class", "assessment_review", "check_in"]
    )
    occurred_at = serializers.DateTimeField()
    next_follow_up_on = serializers.DateField(required=False)

    def validate_occurred_at(self, value):
        if value > timezone.now():
            raise ValidationError("Follow-up cannot be recorded in the future.")
        return value


class MentorInputSerializer(EventInputSerializer):
    mentor_membership_id = serializers.UUIDField()


class InterventionSerializer(serializers.ModelSerializer):
    events = serializers.SerializerMethodField()

    class Meta:
        model = Intervention
        exclude = ["payload_hash"]
        read_only_fields = [field.name for field in Intervention._meta.fields]

    def get_events(self, obj) -> list[dict]:
        return list(
            obj.events.values("id", "actor_id", "kind", "details", "created_at")
        )


class InterventionViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = Intervention.objects.none()
    serializer_class = InterventionSerializer

    @extend_schema(parameters=[CandidateQuerySerializer], responses=OpenApiTypes.OBJECT)
    @action(detail=False, methods=["get"])
    @transaction.atomic
    def candidates(self, request):
        from careers.views import visible_roles
        from skills.reports import analyze_role

        lock_catalogue(request.user)
        s = CandidateQuerySerializer(data=request.query_params)
        s.is_valid(raise_exception=True)
        cohort = get_object_or_404(
            staff_cohorts(request.user).select_related(
                "target_role", "readiness_policy"
            ),
            pk=s.validated_data["cohort_id"],
        )
        if (
            not cohort.readiness_policy_id
            or not cohort.target_role_id
            or cohort.readiness_policy.status != "approved"
        ):
            raise ValidationError(
                "Configure an active target role and approved rubric first."
            )
        get_object_or_404(visible_roles(), pk=cohort.target_role_id)
        learners = student_enrollments(
            cohort, learning=True, readiness=True
        ).select_related("membership__user")
        if learners.count() > 500:
            raise ValidationError(
                "Candidate discovery supports up to 500 consented students per cohort."
            )
        candidates = []
        for enrollment in learners:
            report, _ = analyze_role(
                enrollment.membership.user,
                cohort.target_role,
                cohort.readiness_policy,
                timezone.now(),
                build_roadmap=False,
            )
            if (
                report["status"] == "no_evidence"
                or report["score_percent"] <= s.validated_data["max_score_percent"]
            ):
                candidates.append(
                    {
                        "student_id": str(enrollment.membership.user_id),
                        "score_percent": report["score_percent"],
                        "evidence_coverage_percent": report[
                            "evidence_coverage_percent"
                        ],
                        "status": report["status"],
                        "skill_gaps": report["skills"],
                    }
                )
        audit(request.user, "intervention.candidates.read", cohort)
        return Response(
            {
                "candidates": candidates,
                "threshold": s.validated_data["max_score_percent"],
                "limitations": [
                    "Faculty-selected screening threshold, not a diagnosis or employment prediction.",
                    "Missing evidence is unknown; support decisions require human review.",
                ],
            },
            headers={"Cache-Control": "private, no-store"},
        )

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):
            return self.queryset
        # Correlate enrollment to this exact case's cohort, not merely the institution.
        from django.db.models import Exists, OuterRef

        enrollments = CohortMembership.objects.filter(
            cohort_id=OuterRef("cohort_id"),
            membership_id=OuterRef("student_id"),
            is_active=True,
        )
        return (
            Intervention.objects.annotate(_enrolled=Exists(enrollments))
            .filter(
                Q(student__user=self.request.user)
                | Q(
                    cohort__in=staff_cohorts(self.request.user),
                    _enrolled=True,
                    student__status="active",
                    student__share_learning_data=True,
                    student__user__is_active=True,
                    student__user__status="active",
                )
            )
            .select_related("student", "cohort")
        )

    def writable(self):
        row = self.get_object()
        if row.student.user_id == self.request.user.pk:
            raise PermissionDenied("Student records are read-only for the student.")
        get_object_or_404(staff_cohorts(self.request.user), pk=row.cohort_id)
        return row

    @extend_schema(
        request=InterventionCreateSerializer, responses=InterventionSerializer
    )
    @transaction.atomic
    def create(self, request):
        lock_catalogue(request.user)
        s = InterventionCreateSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        values = dict(s.validated_data)
        member = scoped_student(
            request.user, values.pop("student_id"), values["cohort_id"], learning=True
        )
        signature = fingerprint(s.validated_data)
        old = Intervention.objects.filter(
            author=request.user, request_id=values["request_id"]
        ).first()
        if old:
            if old.payload_hash != signature:
                raise Conflict("Intervention key was used for another request.")
            get_object_or_404(self.get_queryset(), pk=old.pk)
            return Response(self.get_serializer(old).data)
        if values["follow_up_on"] < timezone.localdate():
            raise ValidationError("Initial follow-up cannot be in the past.")
        row = Intervention.objects.create(
            student=member, author=request.user, payload_hash=signature, **values
        )
        audit(request.user, "intervention.create", row)
        return Response(self.get_serializer(row).data, status=201)

    def event(self, row, values, kind):
        signature = fingerprint({"intervention_id": row.pk, "kind": kind, **values})
        old = InterventionEvent.objects.filter(
            actor=self.request.user, request_id=values["request_id"]
        ).first()
        if old:
            if old.payload_hash != signature:
                raise Conflict("Event key was used for another update.")
            return False
        if row.revision != values["revision"]:
            raise Conflict("Intervention changed; reload before editing.")
        if row.status in ["resolved", "cancelled"]:
            raise Conflict(
                "Closed interventions are immutable; create a new intervention."
            )
        # JSON stores timestamps/UUIDs in a portable representation.
        import json

        from django.core.serializers.json import DjangoJSONEncoder

        details = json.loads(
            json.dumps(
                {k: v for k, v in values.items() if k != "request_id"},
                cls=DjangoJSONEncoder,
            )
        )
        InterventionEvent.objects.create(
            intervention=row,
            actor=self.request.user,
            request_id=values["request_id"],
            payload_hash=signature,
            kind=kind,
            details=details,
        )
        row.revision += 1
        return True

    @extend_schema(
        request=InterventionUpdateSerializer, responses=InterventionSerializer
    )
    @transaction.atomic
    def partial_update(self, request, pk=None):
        lock_catalogue(request.user)
        row = self.writable()
        s = InterventionUpdateSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        values = s.validated_data
        if not any(
            k in values for k in ["status", "action_plan", "follow_up_on", "outcome"]
        ):
            raise ValidationError("Provide an intervention update.")
        if values.get("status") in ["resolved", "cancelled"] and not values.get(
            "outcome", row.outcome
        ):
            raise ValidationError(
                "Closing a case requires an outcome or cancellation reason."
            )
        if values.get("follow_up_on", timezone.localdate()) < timezone.localdate():
            raise ValidationError("Next follow-up cannot be in the past.")
        if self.event(row, values, "update"):
            for key in ["status", "action_plan", "follow_up_on", "outcome"]:
                if key in values:
                    setattr(row, key, values[key])
            row.save()
            audit(request.user, "intervention.update", row)
        return Response(self.get_serializer(row).data)

    @extend_schema(request=FollowUpInputSerializer, responses=InterventionSerializer)
    @action(detail=True, methods=["post"], url_path="follow-ups")
    @transaction.atomic
    def follow_ups(self, request, pk=None):
        lock_catalogue(request.user)
        row = self.writable()
        s = FollowUpInputSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        values = s.validated_data
        if values["occurred_at"] < row.created_at:
            raise ValidationError("Follow-up predates this intervention.")
        if values.get("next_follow_up_on", timezone.localdate()) < timezone.localdate():
            raise ValidationError("Next follow-up cannot be in the past.")
        if self.event(row, values, "follow_up"):
            row.follow_up_on = values.get("next_follow_up_on", row.follow_up_on)
            row.status = "in_progress"
            row.save()
            audit(request.user, "intervention.follow_up", row)
        return Response(self.get_serializer(row).data)

    @extend_schema(request=MentorInputSerializer, responses=InterventionSerializer)
    @action(detail=True, methods=["post"], url_path="assign-mentor")
    @transaction.atomic
    def assign_mentor(self, request, pk=None):
        lock_catalogue(request.user)
        row = self.writable()
        s = MentorInputSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        mentor = get_object_or_404(
            InstitutionMembership,
            pk=s.validated_data["mentor_membership_id"],
            institution_id=row.cohort.institution_id,
            status="active",
            role__in=["faculty", "mentor"],
            user__is_active=True,
            user__status="active",
            cohort_enrollments__cohort=row.cohort,
            cohort_enrollments__is_active=True,
        )
        if self.event(row, s.validated_data, "mentor"):
            row.mentor = mentor
            row.save()
            audit(request.user, "intervention.mentor.assign", row)
        return Response(self.get_serializer(row).data)
