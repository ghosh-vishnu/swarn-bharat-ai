from django.conf import settings
from drf_spectacular.utils import extend_schema
from rest_framework import mixins, viewsets
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from common.permissions import IsAcademyAdmin
from reporting.services import audit

from . import runner, services
from .models import CodingQuestion, Execution
from .serializers import (
    CodingQuestionAdminSerializer,
    CodingQuestionSerializer,
    CodingSubmissionInputSerializer,
    ExecutionInputSerializer,
    ExecutionSerializer,
)


class RuntimeView(APIView):
    @extend_schema(responses=dict)
    def get(self, request):
        try:
            runtimes, available, reason = runner.runtimes(), True, ""
        except runner.SandboxUnavailable:
            runtimes, available, reason = (
                [],
                False,
                "Isolated execution service is not ready.",
            )
        return Response(
            {
                "available": available,
                "reason": reason,
                "runtimes": runtimes,
                "limits": {
                    "source_bytes": settings.CODING_SOURCE_MAX_BYTES,
                    "stdin_bytes": settings.CODING_STDIN_MAX_BYTES,
                    "output_bytes": settings.CODING_OUTPUT_MAX_BYTES,
                    "cpu_seconds": settings.CODING_CPU_SECONDS,
                    "wall_seconds": settings.CODING_WALL_SECONDS,
                    "memory_kb": settings.CODING_MEMORY_KB,
                },
            }
        )


class CodingQuestionViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = CodingQuestionSerializer
    queryset = CodingQuestion.objects.none()

    def get_queryset(self):
        return services.public_questions()


class CodingQuestionAdminViewSet(viewsets.ModelViewSet):
    permission_classes = [IsAcademyAdmin]
    serializer_class = CodingQuestionAdminSerializer
    queryset = CodingQuestion.objects.all()
    http_method_names = ["get", "post", "patch", "head", "options"]

    def perform_create(self, serializer):
        row = serializer.save(author=self.request.user)
        audit(self.request.user, "coding_question.create", row)

    def perform_update(self, serializer):
        row = serializer.save()
        audit(self.request.user, "coding_question.update", row)


class ExecutionViewSet(
    mixins.ListModelMixin, mixins.RetrieveModelMixin, viewsets.GenericViewSet
):
    serializer_class = ExecutionSerializer
    queryset = Execution.objects.none()
    throttle_scope = "ai"

    def get_throttles(self):
        return super().get_throttles() + (
            [ScopedRateThrottle()] if self.action == "create" else []
        )

    def get_queryset(self):
        return Execution.objects.filter(owner=self.request.user)

    def retrieve(self, request, *args, **kwargs):
        from django.utils import timezone

        row = self.get_object()
        if row.state not in {"completed", "failed"} and row.deadline <= timezone.now():
            services.fail(row.pk, "execution_expired")
            row.refresh_from_db()
        return Response(ExecutionSerializer(row).data)

    @extend_schema(
        request=ExecutionInputSerializer, responses={202: ExecutionSerializer}
    )
    def create(self, request):
        data = ExecutionInputSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        row = services.create_execution(request.user, data.validated_data)
        return Response(ExecutionSerializer(row).data, status=202)


class CodingSubmissionViewSet(ExecutionViewSet):
    def get_queryset(self):
        return super().get_queryset().filter(kind="submission")

    @extend_schema(
        request=CodingSubmissionInputSerializer, responses={202: ExecutionSerializer}
    )
    def create(self, request):
        data = CodingSubmissionInputSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        row = services.create_execution(request.user, data.validated_data, graded=True)
        return Response(ExecutionSerializer(row).data, status=202)
