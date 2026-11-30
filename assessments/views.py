from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from drf_spectacular.utils import extend_schema
from rest_framework import mixins, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle

from common.permissions import IsAcademyAdmin, IsContentReviewer
from reporting.services import audit

from . import services
from .generation import generate_quiz
from .models import Assessment, Attempt, PracticeAnswer, Question, QuizGeneration
from .serializers import (
    AssessmentCreateSerializer,
    AssessmentSerializer,
    AttemptSerializer,
    AutosaveSerializer,
    BulkImportSerializer,
    GenerateSerializer,
    PracticeHistorySerializer,
    PracticeSerializer,
    QuestionAdminSerializer,
    QuestionSerializer,
    ResponseSerializer,
    ReviewSerializer,
    StartSerializer,
)


class QuestionViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = QuestionSerializer

    def get_queryset(self):
        qs = services.visible_questions()
        for param, field in [
            ("topic", "topic_id"),
            ("subject", "topic__subject_id"),
            ("difficulty", "difficulty"),
            ("kind", "kind"),
        ]:
            if self.request.query_params.get(param):
                qs = qs.filter(**{field: self.request.query_params[param]})
        if self.request.query_params.get("search"):
            qs = qs.filter(text__icontains=self.request.query_params["search"][:200])
        return qs

    @extend_schema(request=PracticeSerializer)
    @action(detail=True, methods=["post"])
    def attempt(self, request, pk=None):
        q = self.get_object()
        s = PracticeSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        result = services.practice(request.user, q.pk, **s.validated_data)
        return Response(
            {
                "id": str(result.pk),
                "correct": result.correct,
                "correct_answer": q.correct_answer,
                "explanation": q.explanation,
                "evaluation": "objective" if q.kind == "mcq" else "self_review",
            }
        )


class QuestionAdminViewSet(viewsets.ModelViewSet):
    permission_classes = [IsContentReviewer]
    serializer_class = QuestionAdminSerializer
    queryset = Question.objects.select_related("topic", "author", "reviewer").all()

    @transaction.atomic
    def perform_create(self, serializer):
        q = serializer.save(author=self.request.user)
        audit(self.request.user, "question.create", q)

    @transaction.atomic
    def perform_update(self, serializer):
        # Serialize updates with review actions so published data cannot change mid-review.
        q = Question.objects.select_for_update().get(pk=serializer.instance.pk)
        if q.status not in {"draft", "rejected"}:
            raise ValidationError("Question is immutable in its current state.")
        serializer.instance = q
        q = serializer.save(
            author=self.request.user, reviewer=None, status="draft", review_note=""
        )
        audit(self.request.user, "question.update", q)

    @transaction.atomic
    def perform_destroy(self, instance):
        q = Question.objects.select_for_update().get(pk=instance.pk)
        q.status = "archived"
        q.save()
        audit(self.request.user, "question.archive", q)

    @extend_schema(request=ReviewSerializer, responses=QuestionAdminSerializer)
    @action(detail=True, methods=["post"])
    def submit(self, request, pk=None):
        return Response(
            QuestionAdminSerializer(
                services.review_question(request.user, pk, "submit")
            ).data
        )

    @extend_schema(request=ReviewSerializer, responses=QuestionAdminSerializer)
    @action(detail=True, methods=["post"])
    def publish(self, request, pk=None):
        s = ReviewSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        return Response(
            QuestionAdminSerializer(
                services.review_question(
                    request.user, pk, "publish", s.validated_data["note"]
                )
            ).data
        )

    @extend_schema(request=ReviewSerializer, responses=QuestionAdminSerializer)
    @action(detail=True, methods=["post"])
    def reject(self, request, pk=None):
        s = ReviewSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        return Response(
            QuestionAdminSerializer(
                services.review_question(
                    request.user, pk, "reject", s.validated_data["note"]
                )
            ).data
        )

    @extend_schema(
        request=BulkImportSerializer, responses=QuestionAdminSerializer(many=True)
    )
    @action(detail=False, methods=["post"], url_path="bulk-import")
    @transaction.atomic
    def bulk_import(self, request):
        s = BulkImportSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        rows = [
            Question.objects.create(author=request.user, **data)
            for data in s.validated_data["questions"]
        ]
        for q in rows:
            audit(request.user, "question.import", q)
        return Response(QuestionAdminSerializer(rows, many=True).data, status=201)


class AssessmentViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = AssessmentSerializer
    queryset = Assessment.objects.all()
    throttle_scope = "ai"

    def get_throttles(self):
        if self.action == "generate":
            return super().get_throttles() + [ScopedRateThrottle()]
        return super().get_throttles()

    def get_queryset(self):
        return Assessment.objects.filter(Q(published=True) | Q(owner=self.request.user))

    @extend_schema(request=GenerateSerializer)
    @action(detail=False, methods=["post"])
    def generate(self, request):
        s = GenerateSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        job = generate_quiz(request.user, s.validated_data)
        return Response(
            {
                "id": str(job.pk),
                "state": job.state,
                "error_code": job.error_code,
                "assessment": AssessmentSerializer(job.assessment).data
                if job.assessment_id
                else None,
            }
        )

    @action(
        detail=False,
        methods=["get"],
        url_path=r"generations/(?P<request_id>[0-9a-f-]{36})",
    )
    def generation_status(self, request, request_id=None):
        job = get_object_or_404(
            QuizGeneration, owner=request.user, request_id=request_id
        )
        return Response(
            {
                "id": str(job.pk),
                "state": job.state,
                "error_code": job.error_code,
                "assessment": AssessmentSerializer(job.assessment).data
                if job.assessment_id
                else None,
            }
        )


class AssessmentAdminViewSet(viewsets.ReadOnlyModelViewSet):
    permission_classes = [IsAcademyAdmin]
    serializer_class = AssessmentSerializer
    queryset = Assessment.objects.all()

    @extend_schema(
        request=AssessmentCreateSerializer, responses={201: AssessmentSerializer}
    )
    @transaction.atomic
    def create(self, request):
        s = AssessmentCreateSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        data = s.validated_data.copy()
        ids = data.pop("question_ids")
        questions = {q.pk: q for q in services.visible_questions().filter(pk__in=ids)}
        if len(questions) != len(ids) or any(
            q.kind != "mcq" for q in questions.values()
        ):
            raise ValidationError("Select only published objective questions.")
        a = Assessment.objects.create(
            owner=request.user,
            questions=[services.snapshot(questions[i]) for i in ids],
            **data,
        )
        audit(request.user, "assessment.create", a)
        return Response(AssessmentSerializer(a).data, status=201)

    @action(detail=True, methods=["post"])
    @transaction.atomic
    def archive(self, request, pk=None):
        a = get_object_or_404(Assessment.objects.select_for_update(), pk=pk)
        a.published = False
        a.save()
        audit(request.user, "assessment.archive", a)
        return Response(AssessmentSerializer(a).data)


class AttemptViewSet(
    mixins.ListModelMixin, mixins.RetrieveModelMixin, viewsets.GenericViewSet
):
    serializer_class = AttemptSerializer
    queryset = Attempt.objects.all()

    def get_queryset(self):
        return Attempt.objects.filter(owner=self.request.user).prefetch_related(
            "responses"
        )

    @extend_schema(request=StartSerializer, responses={201: AttemptSerializer})
    def create(self, request):
        s = StartSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        return Response(
            AttemptSerializer(services.start(request.user, **s.validated_data)).data,
            status=201,
        )

    def retrieve(self, request, *args, **kwargs):
        a = self.get_object()
        if a.state == "running" and a.deadline <= timezone.now():
            a = services.submit(request.user, a.pk)
        return Response(AttemptSerializer(a).data)

    @extend_schema(request=AutosaveSerializer, responses=ResponseSerializer)
    @action(
        detail=True,
        methods=["put"],
        url_path=r"responses/(?P<question_id>[0-9a-f-]{36})",
    )
    def save_response(self, request, pk=None, question_id=None):
        s = AutosaveSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        data = s.validated_data
        result = services.autosave(
            request.user,
            pk,
            question_id,
            data["answer"],
            data["marked_for_review"],
            data["revision"],
        )
        if result is None:
            return Response(
                {"detail": "Attempt already submitted or expired."}, status=409
            )
        return Response(ResponseSerializer(result).data)

    @action(detail=True, methods=["post"])
    def submit(self, request, pk=None):
        a = services.submit(request.user, pk)
        return Response(a.result)

    @action(detail=True, methods=["get"])
    def result(self, request, pk=None):
        a = self.get_object()
        if a.state == "running" and a.deadline > timezone.now():
            return Response(
                {"detail": "Submit assessment before viewing results."}, status=409
            )
        return Response(services.submit(request.user, a.pk).result)


class PracticeHistoryViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = PracticeHistorySerializer
    queryset = PracticeAnswer.objects.all()

    def get_queryset(self):
        return PracticeAnswer.objects.filter(owner=self.request.user).order_by(
            "-created_at", "-id"
        )
