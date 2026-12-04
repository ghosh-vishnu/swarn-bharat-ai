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
    QuestionFilterSerializer,
    BatchAutosaveSerializer,
)


def filter_questions(queryset, params, *, admin=False):
    # Pagination keys are handled by DRF; validate only supplied non-empty filters.
    serializer = QuestionFilterSerializer(data={key: value for key, value in params.items() if value})
    serializer.is_valid(raise_exception=True)
    values = serializer.validated_data
    for key, field in [('subject', 'topic__subject_id'), ('topic', 'topic_id'),
                       ('difficulty', 'difficulty'), ('kind', 'kind')]:
        if key in values:
            queryset = queryset.filter(**{field: values[key]})
    if admin and values.get('status'):
        queryset = queryset.filter(status=values['status'])
    if values.get('search'):
        queryset = queryset.filter(text__icontains=values['search'])
    if values.get('tag'):
        queryset = queryset.filter(tags__contains=[values['tag']])
    if values.get('chapter'):
        from knowledge.models import Topic
        # Traverse bounded by the finite node set, including nested topics and excluding cycles.
        nodes = dict(Topic.objects.values_list('id', 'parent_id'))
        root = values['chapter']
        selected, frontier = {root}, {root}
        while frontier:
            frontier = {node for node, parent in nodes.items() if parent in frontier} - selected
            selected.update(frontier)
        queryset = queryset.filter(topic_id__in=selected)
    return queryset


@extend_schema(parameters=[QuestionFilterSerializer])
class QuestionViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = QuestionSerializer

    def get_queryset(self):
        qs = services.visible_questions()
        return filter_questions(qs, self.request.query_params) if self.action == 'list' else qs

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


@extend_schema(parameters=[QuestionFilterSerializer])
class QuestionAdminViewSet(viewsets.ModelViewSet):
    permission_classes = [IsContentReviewer]
    serializer_class = QuestionAdminSerializer
    queryset = Question.objects.select_related("topic", "author", "reviewer").all()

    def get_queryset(self):
        return filter_questions(self.queryset, self.request.query_params, admin=True) if self.action == 'list' else self.queryset

    @transaction.atomic
    def perform_create(self, serializer):
        serializer.validated_data.pop('expected_updated_at', None)
        q = serializer.save(author=self.request.user)
        audit(self.request.user, "question.create", q)

    @transaction.atomic
    def perform_update(self, serializer):
        # Serialize updates with review actions so published data cannot change mid-review.
        q = Question.objects.select_for_update().get(pk=serializer.instance.pk)
        expected = serializer.validated_data.get('expected_updated_at', serializer.instance.updated_at)
        if q.updated_at != expected:
            raise services.Conflict('Question changed. Reload it before editing.')
        if q.status not in {"draft", "rejected"}:
            raise ValidationError("Question is immutable in its current state.")
        # Revalidate against the locked current row, rather than merging stale fields.
        current = self.get_serializer(q, data=self.request.data, partial=serializer.partial)
        current.is_valid(raise_exception=True)
        current.validated_data.pop('expected_updated_at', None)
        q = current.save(
            author=self.request.user, reviewer=None, status="draft", review_note=""
        )
        serializer.instance = q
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
            Question.objects.create(author=request.user, **{key: value for key, value in data.items() if key != 'expected_updated_at'})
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
        queryset = Assessment.objects.filter(Q(published=True) | Q(owner=self.request.user))
        if self.action == 'list':
            for field in ['kind']:
                if self.request.query_params.get(field):
                    queryset = queryset.filter(**{field: self.request.query_params[field]})
            if self.request.query_params.get('search'):
                queryset = queryset.filter(title__icontains=self.request.query_params['search'][:200])
        return queryset

    @extend_schema(request=AssessmentCreateSerializer, responses={201: AssessmentSerializer})
    def create(self, request):
        serializer = AssessmentCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        assessment = services.create_assessment(request.user, serializer.validated_data,
            allow_publish=IsAcademyAdmin().has_permission(request, self))
        return Response(AssessmentSerializer(assessment).data, status=201)

    @extend_schema(responses=dict)
    @action(detail=False, methods=['get'])
    def capabilities(self, request):
        from common.generation import prepare, GenerationUnavailable
        from django.conf import settings
        available = False
        try:
            _, routes, _ = prepare('quiz', {'context': '', 'language': 'en', 'level': 'beginner', 'count': 1, 'difficulty': 'beginner'})
            available = any(settings.AI_PROVIDER_KEYS.get(route.model.provider.code) for route in routes)
        except GenerationUnavailable:
            pass
        return Response({'generation_available': available, 'max_questions': 200, 'max_generated_questions': 30})

    @extend_schema(request=GenerateSerializer)
    @action(detail=False, methods=["post"])
    def generate(self, request):
        s = GenerateSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        job = generate_quiz(request.user, s.validated_data)
        return Response(
            {
                "id": str(job.pk),
                'request_id': str(job.request_id),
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
        from rest_framework import serializers
        key = serializers.UUIDField().run_validation(request_id)
        owned = QuizGeneration.objects.filter(owner=request.user)
        job = owned.filter(request_id=key).first() or get_object_or_404(owned, pk=key)
        if job.state == 'running' and job.deadline <= timezone.now():
            from .generation import expire_generation
            expire_generation(job.pk)
            job.refresh_from_db()
        return Response(
            {
                "id": str(job.pk),
                'request_id': str(job.request_id),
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
        a = services.create_assessment(request.user, s.validated_data, allow_publish=True)
        return Response(AssessmentSerializer(a).data, status=201)

    @extend_schema(request=None, responses=AssessmentSerializer)
    @action(detail=True, methods=['post'])
    @transaction.atomic
    def publish(self, request, pk=None):
        assessment = get_object_or_404(Assessment.objects.select_for_update(), pk=pk)
        if assessment.generated:
            raise ValidationError('AI-generated private practice cannot be published as reviewed assessment.')
        ids = [question['id'] for question in assessment.questions]
        if services.visible_questions().filter(pk__in=ids).count() != len(ids):
            raise ValidationError('All source questions must still be published and active.')
        assessment.published = True
        assessment.save(update_fields=['published', 'updated_at'])
        audit(request.user, 'assessment.publish', assessment)
        return Response(AssessmentSerializer(assessment).data)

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
        return Attempt.objects.filter(owner=self.request.user).select_related('assessment').prefetch_related(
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

    @extend_schema(request=AutosaveSerializer, responses=ResponseSerializer, methods=['PUT'], operation_id='tests_put_question_response')
    @extend_schema(request=AutosaveSerializer, responses=ResponseSerializer, methods=['PATCH'], operation_id='tests_patch_question_response')
    @action(
        detail=True,
        methods=["put", "patch"],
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

    @extend_schema(request=BatchAutosaveSerializer, responses=ResponseSerializer(many=True))
    @action(detail=True, methods=['patch'], url_path='responses')
    def save_responses(self, request, pk=None):
        serializer = BatchAutosaveSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        result = services.autosave_batch(request.user, pk, serializer.validated_data['responses'])
        if result is None:
            return Response({'detail': 'Attempt already submitted or expired.'}, status=409)
        return Response(ResponseSerializer(result, many=True).data)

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
