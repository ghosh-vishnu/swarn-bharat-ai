from collections import defaultdict

from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from drf_spectacular.utils import extend_schema
from rest_framework import serializers, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.generics import get_object_or_404
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.models import User
from ai_tutor.services import Conflict
from coursework.services import fingerprint
from reporting.analytics import progress
from reporting.services import audit
from skills.graph import lock_catalogue
from skills.reports import analyze_role, policy_snapshot

from .access import (
    active_memberships,
    scoped_student,
    staff_cohorts,
    student_enrollments,
)
from .models import Cohort, CohortMembership, FacultyFeedback
from .serializers import (
    CohortReportSerializer,
    CohortSerializer,
    FacultyFeedbackInputSerializer,
    FacultyFeedbackSerializer,
    FacultyProgressSerializer,
    FacultyStudentQuerySerializer,
    FacultyStudentSerializer,
    FacultySummarySerializer,
)


def require_staff(user):
    if (
        not active_memberships(user)
        .filter(role__in=["institution_admin", "faculty", "mentor"])
        .exists()
    ):
        raise PermissionDenied(
            "An active faculty, mentor or institution administrator membership is required."
        )


def roster(user):
    return CohortMembership.objects.filter(
        cohort__in=staff_cohorts(user),
        is_active=True,
        membership__status="active",
        membership__role="student",
        membership__user__is_active=True,
        membership__user__status="active",
    ).select_related("membership__user", "cohort")


class FacultyDashboardView(APIView):
    serializer_class = FacultySummarySerializer

    def get(self, request):
        require_staff(request.user)
        rows = roster(request.user)
        return Response(
            {
                "cohorts": staff_cohorts(request.user).count(),
                "students": rows.values("membership__user_id").distinct().count(),
                "learning_consent": rows.filter(membership__share_learning_data=True)
                .values("membership_id")
                .distinct()
                .count(),
                "readiness_consent": rows.filter(membership__share_readiness_data=True)
                .values("membership_id")
                .distinct()
                .count(),
            }
        )


class FacultyCohortViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = Cohort.objects.none()
    serializer_class = CohortSerializer

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):
            return self.queryset
        require_staff(self.request.user)
        return staff_cohorts(self.request.user)


class FacultyStudentViewSet(viewsets.GenericViewSet):
    queryset = User.objects.none()
    serializer_class = FacultyStudentSerializer

    def list(self, request):
        require_staff(request.user)
        rows = roster(request.user)
        if "cohort_id" in request.query_params:
            cohort_id = serializers.UUIDField().run_validation(
                request.query_params["cohort_id"]
            )
            get_object_or_404(staff_cohorts(request.user), pk=cohort_id)
            rows = rows.filter(cohort_id=cohort_id)
        page = self.paginate_queryset(rows)
        return self.get_paginated_response(
            [
                {
                    "user_id": str(row.membership.user_id),
                    "full_name": row.membership.user.full_name,
                    "membership_id": str(row.membership_id),
                    "cohort_id": str(row.cohort_id),
                    "institution_id": str(row.cohort.institution_id),
                }
                for row in page
            ]
        )

    @extend_schema(
        parameters=[FacultyStudentQuerySerializer], responses=FacultyProgressSerializer
    )
    @action(detail=True, methods=["get"])
    @transaction.atomic
    def progress(self, request, pk=None):
        lock_catalogue(request.user)
        require_staff(request.user)
        query = FacultyStudentQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        cohort_id = query.validated_data["cohort_id"]
        student = scoped_student(
            request.user,
            serializers.UUIDField().run_validation(pk),
            cohort_id,
            learning=True,
        )
        cohort = get_object_or_404(
            staff_cohorts(request.user).select_related("program"), pk=cohort_id
        )
        subjects = cohort.program.subjects.filter(is_active=True)
        return Response(
            {
                "student_id": str(student.user_id),
                "cohort_id": str(cohort.pk),
                "subjects": [
                    {
                        "subject_id": str(subject.pk),
                        "subject_name": subject.name,
                        "progress": progress(student.user, subject),
                    }
                    for subject in subjects
                ],
                "scope": "Student consent; only subjects configured in the assigned cohort program.",
            }
        )


class FacultyFeedbackViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = FacultyFeedbackSerializer
    queryset = FacultyFeedback.objects.none()

    def get_queryset(self):
        cohorts = staff_cohorts(self.request.user)
        enrolled = CohortMembership.objects.filter(
            cohort__in=cohorts,
            is_active=True,
            membership__status="active",
            membership__role="student",
            membership__share_learning_data=True,
        ).values("membership_id")
        return FacultyFeedback.objects.filter(
            Q(student__user=self.request.user)
            | Q(
                cohort__in=cohorts,
                student_id__in=enrolled,
                student__user__is_active=True,
                student__user__status="active",
            )
        )

    @extend_schema(
        request=FacultyFeedbackInputSerializer, responses=FacultyFeedbackSerializer
    )
    @transaction.atomic
    def create(self, request):
        lock_catalogue(request.user)
        require_staff(request.user)
        serializer = FacultyFeedbackInputSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        values = serializer.validated_data
        member = scoped_student(
            request.user, values["student_id"], values["cohort_id"], learning=True
        )
        signature = fingerprint(values)
        old = FacultyFeedback.objects.filter(
            author=request.user, request_id=values["request_id"]
        ).first()
        if old:
            if old.payload_hash != signature:
                raise Conflict("Feedback key was used for a different message.")
            return Response(self.get_serializer(old).data)
        row = FacultyFeedback.objects.create(
            cohort_id=values["cohort_id"],
            student=member,
            author=request.user,
            request_id=values["request_id"],
            payload_hash=signature,
            text=values["text"],
            kind=values["kind"],
        )
        audit(request.user, "faculty.feedback.create", row)
        return Response(self.get_serializer(row).data, status=201)


def cohort_report(user, cohort_id, institution_id=None):
    require_staff(user)
    qs = staff_cohorts(user).select_related("readiness_policy", "target_role")
    if institution_id:
        qs = qs.filter(institution_id=institution_id)
    cohort = get_object_or_404(qs, pk=cohort_id)
    minimum = 5
    enrolled = student_enrollments(cohort)
    consenting = student_enrollments(cohort, readiness=True).select_related(
        "membership__user"
    )
    count = consenting.count()
    now = timezone.now()
    base = {
        "cohort_id": str(cohort.pk),
        "generated_at": now,
        "suppressed": count < minimum,
        "minimum_group_size": minimum,
        "enrolled_students": enrolled.count(),
        "consenting_students": count,
        "mean_readiness_percent": None,
        "mean_evidence_coverage_percent": None,
        "skill_gaps": [],
        "policy": None,
        "limitations": [
            "Only active enrolled students with explicit readiness consent are included.",
            "Aggregates for fewer than five consenting students are suppressed.",
            "Readiness is an educational estimate from unproctored evidence, not employment probability.",
        ],
    }
    if (
        not cohort.target_role_id
        or not cohort.readiness_policy_id
        or cohort.readiness_policy.status != "approved"
    ):
        raise ValidationError(
            "Configure a target role and approved rubric for this cohort."
        )
    from careers.views import visible_roles

    get_object_or_404(visible_roles(), pk=cohort.target_role_id)
    base["policy"] = policy_snapshot(cohort.readiness_policy)
    if count < minimum:
        return base
    if count > 1000:
        raise ValidationError(
            "Cohorts above 1000 students require asynchronous reporting."
        )
    scores, coverage = [], []
    skills = defaultdict(lambda: {"observations": [], "unknown": 0, "below_target": 0})
    for enrollment in consenting.iterator():
        report, _ = analyze_role(
            enrollment.membership.user,
            cohort.target_role,
            cohort.readiness_policy,
            now,
            build_roadmap=False,
        )
        scores.append(report["score_percent"])
        coverage.append(report["evidence_coverage_percent"])
        for skill in report["skills"]:
            row = skills[(skill["skill_id"], skill["skill_name"])]
            row["unknown"] += int(skill["gap_status"] == "unknown")
            row["below_target"] += int(skill["gap_status"] == "below_target")
            if skill["measured_score_percent"] is not None:
                row["observations"].append(skill["measured_score_percent"])
    base["mean_readiness_percent"] = round(sum(scores) / count, 2)
    base["mean_evidence_coverage_percent"] = round(sum(coverage) / count, 2)
    base["skill_gaps"] = [
        {
            "skill_id": key[0],
            "skill_name": key[1],
            "measured_students": len(value["observations"]),
            "mean_assessment_percent": round(
                sum(value["observations"]) / len(value["observations"]), 2
            )
            if len(value["observations"]) >= minimum
            else None,
            "unknown_students": value["unknown"]
            if value["unknown"] >= minimum
            else None,
            "below_target_students": value["below_target"]
            if value["below_target"] >= minimum
            else None,
        }
        for key, value in skills.items()
    ]
    return base


class CohortReadinessView(APIView):
    serializer_class = CohortReportSerializer

    @transaction.atomic
    def get(self, request, cohort_id, institution_id=None):
        lock_catalogue(request.user)
        result = cohort_report(request.user, cohort_id, institution_id)
        audit(
            request.user,
            "cohort_report.read",
            get_object_or_404(staff_cohorts(request.user), pk=cohort_id),
        )
        return Response(result)
