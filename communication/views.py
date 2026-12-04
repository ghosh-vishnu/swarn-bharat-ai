import uuid

from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from drf_spectacular.utils import extend_schema
from rest_framework import viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle

from ai_tutor.services import Conflict
from careers.views import ManagedCatalogueViewSet, visible_roles
from common.permissions import IsAcademyAdmin
from coursework.services import fingerprint, lock_user

from .models import (
    CommunicationAssessment,
    CommunicationExercise,
    CommunicationPractice,
    InterviewResponse,
    InterviewSession,
)
from .serializers import (
    AssessmentInputSerializer,
    CommunicationAssessmentSerializer,
    CommunicationPracticeSerializer,
    ExerciseSerializer,
    InterviewAnswerSerializer,
    InterviewInputSerializer,
    InterviewSerializer,
)
from .services import assess, fail_assessment


class ExerciseViewSet(ManagedCatalogueViewSet):
    queryset = CommunicationExercise.objects.all()
    serializer_class = ExerciseSerializer

    def get_queryset(self):
        qs = super().get_queryset()
        if not IsAcademyAdmin().has_permission(self.request, self):
            qs = qs.filter(Q(role__isnull=True) | Q(role__in=visible_roles()))
        for key in ["category", "difficulty"]:
            if key in self.request.query_params:
                from rest_framework import serializers

                value = serializers.ChoiceField(
                    choices=CommunicationExercise._meta.get_field(key).choices
                ).run_validation(self.request.query_params[key])
                qs = qs.filter(**{key: value})
        return qs


class PracticeViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = CommunicationPractice.objects.none()
    serializer_class = CommunicationPracticeSerializer

    def get_queryset(self):
        return CommunicationPractice.objects.filter(
            owner=self.request.user
        ).prefetch_related("assessments")

    @transaction.atomic
    def create(self, request):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        signature = fingerprint(data)
        lock_user(request.user)
        old = self.get_queryset().filter(request_id=data["request_id"]).first()
        if old:
            if old.payload_hash != signature:
                raise Conflict(
                    "Practice request key was already used with different content."
                )
            return Response(self.get_serializer(old).data)
        row = serializer.save(owner=request.user, payload_hash=signature)
        return Response(self.get_serializer(row).data, status=201)


class HistoryViewSet(PracticeViewSet):
    http_method_names = ["get", "head", "options"]


class AssessmentViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = CommunicationAssessment.objects.none()
    serializer_class = CommunicationAssessmentSerializer
    throttle_scope = "ai"

    def get_throttles(self):
        return (
            [*super().get_throttles(), ScopedRateThrottle()]
            if self.action == "create"
            else super().get_throttles()
        )

    def get_queryset(self):
        return CommunicationAssessment.objects.filter(owner=self.request.user)

    @extend_schema(
        request=AssessmentInputSerializer, responses=CommunicationAssessmentSerializer
    )
    def create(self, request):
        serializer = AssessmentInputSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        row = assess(request.user, serializer.validated_data)
        return Response(
            CommunicationAssessmentSerializer(row).data,
            status=202 if row.state == "running" else 200,
        )

    def retrieve(self, request, *args, **kwargs):
        row = self.get_object()
        if row.state == "running" and row.deadline <= timezone.now():
            fail_assessment(row.pk, "assessment_expired")
            row.refresh_from_db()
        return Response(self.get_serializer(row).data)


class InterviewViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = InterviewSession.objects.none()
    serializer_class = InterviewSerializer

    def get_queryset(self):
        return InterviewSession.objects.filter(
            owner=self.request.user
        ).prefetch_related("answers__practice")

    @extend_schema(request=InterviewInputSerializer, responses=InterviewSerializer)
    @transaction.atomic
    def create(self, request):
        serializer = InterviewInputSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        signature = fingerprint(data)
        lock_user(request.user)
        old = self.get_queryset().filter(request_id=data["request_id"]).first()
        if old:
            if old.payload_hash != signature:
                raise Conflict("Interview key was used with different settings.")
            return Response(self.get_serializer(old).data)
        role = None
        if data.get("role_id"):
            from django.shortcuts import get_object_or_404

            role = get_object_or_404(visible_roles(), pk=data["role_id"])
        qs = CommunicationExercise.objects.filter(
            is_active=True, category="interview", difficulty=data["difficulty"]
        )
        qs = (
            qs.filter(Q(role=role) | Q(role__isnull=True))
            if role
            else qs.filter(role__isnull=True)
        )
        # Stable, approved question snapshots; later catalogue edits cannot alter a session.
        questions = [
            {"exercise_id": str(row.pk), "title": row.title, "prompt": row.prompt}
            for row in qs.order_by("id")[: data["question_count"]]
        ]
        if len(questions) < data["question_count"]:
            raise ValidationError(
                "Not enough approved interview questions for these settings."
            )
        row = InterviewSession.objects.create(
            owner=request.user,
            request_id=data["request_id"],
            payload_hash=signature,
            role=role,
            difficulty=data["difficulty"],
            questions=questions,
        )
        return Response(self.get_serializer(row).data, status=201)

    @extend_schema(request=InterviewAnswerSerializer, responses=InterviewSerializer)
    @action(detail=True, methods=["post"])
    @transaction.atomic
    def responses(self, request, pk=None):
        lock_user(request.user)
        row = self.get_queryset().select_for_update().get(pk=self.get_object().pk)
        serializer = InterviewAnswerSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        if data["position"] >= len(row.questions):
            raise ValidationError(
                {"position": "Question is not part of this interview."}
            )
        old = (
            row.answers.filter(position=data["position"])
            .select_related("practice")
            .first()
        )
        if old:
            if old.practice.response != data[
                "response"
            ] or old.practice.self_rating != data.get("self_rating"):
                raise Conflict(
                    "Answer already submitted. Start a new practice for a revised answer."
                )
            return Response(self.get_serializer(row).data)
        if row.state != "active":
            raise Conflict("Interview is completed.")
        question = row.questions[data["position"]]
        practice = CommunicationPractice.objects.create(
            owner=request.user,
            request_id=uuid.uuid4(),
            payload_hash=fingerprint(data),
            category="interview",
            prompt=question["prompt"],
            response=data["response"],
            self_rating=data.get("self_rating"),
            language="en",
        )
        InterviewResponse.objects.create(
            session=row, position=data["position"], practice=practice
        )
        row._prefetched_objects_cache = {}
        if row.answers.count() == len(row.questions):
            row.state, row.completed_at = "completed", timezone.now()
            row.save(update_fields=["state", "completed_at", "updated_at"])
        return Response(self.get_serializer(row).data, status=201)
