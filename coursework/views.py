from django.db import transaction
from django.db.models import Q
from django.http import FileResponse, Http404
from django.utils import timezone
from drf_spectacular.utils import extend_schema
from rest_framework import serializers, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied
from rest_framework.generics import get_object_or_404
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle

from ai_tutor.services import Conflict
from common.permissions import IsContentReviewer
from documents.services import scan_cleared
from documents.storage import private_storage
from reporting.services import audit

from . import services
from .models import Assignment, Project, ProjectGeneration, Submission
from .serializers import (
    AssignmentSerializer,
    CourseworkFeedbackSerializer,
    FeedbackInputSerializer,
    ProjectGenerateSerializer,
    ProjectSerializer,
    SubmissionEditSerializer,
    SubmissionInputSerializer,
    SubmissionSerializer,
)


class WorkViewSet(viewsets.ModelViewSet):
    http_method_names = ["get", "post", "patch", "head", "options"]
    throttle_scope = "ai"

    def get_throttles(self):
        return super().get_throttles() + (
            [ScopedRateThrottle()] if self.action == "generate" else []
        )

    @extend_schema(responses=dict)
    @action(detail=False, methods=["get"])
    def capabilities(self, request):
        from django.conf import settings

        from common.generation import GenerationUnavailable, prepare

        available = False
        try:
            _, routes, _ = prepare(
                "project" if self.queryset.model is Project else "assignment",
                {"context": "", "language": "en", "level": "beginner"},
            )
            available = any(
                settings.AI_PROVIDER_KEYS.get(route.model.provider.code)
                for route in routes
            )
        except GenerationUnavailable:
            pass
        return Response(
            {"ai_available": available, "max_documents": 5, "max_links": 10}
        )

    def get_queryset(self):
        queryset = services.visible_work(self.queryset, self.request.user)
        if self.action in {"partial_update", "update"}:
            queryset = queryset.filter(owner=self.request.user)
        if self.action == "list":
            for field in ["category", "difficulty"]:
                if self.request.query_params.get(field):
                    queryset = queryset.filter(
                        **{field: self.request.query_params[field][:100]}
                    )
            if self.request.query_params.get("subject"):
                key = serializers.UUIDField().run_validation(
                    self.request.query_params["subject"]
                )
                queryset = queryset.filter(subject_id=key)
            if self.request.query_params.get("search"):
                queryset = queryset.filter(
                    title__icontains=self.request.query_params["search"][:200]
                )
        return queryset

    @transaction.atomic
    def perform_create(self, serializer):
        services.lock_user(self.request.user)
        serializer.validated_data.pop("expected_updated_at", None)
        row = serializer.save(owner=self.request.user)
        audit(self.request.user, row._meta.model_name + ".create", row)

    @transaction.atomic
    def perform_update(self, serializer):
        services.lock_user(self.request.user)
        row = get_object_or_404(
            self.queryset.select_for_update(),
            owner=self.request.user,
            pk=serializer.instance.pk,
        )
        if (
            serializer.validated_data.get(
                "expected_updated_at", serializer.instance.updated_at
            )
            != row.updated_at
        ):
            raise Conflict("Work changed. Reload before editing.")
        current = self.get_serializer(row, data=self.request.data, partial=True)
        current.is_valid(raise_exception=True)
        current.validated_data.pop("expected_updated_at", None)
        row = current.save()
        serializer.instance = row
        audit(self.request.user, row._meta.model_name + ".update", row)

    @extend_schema(
        request=SubmissionInputSerializer, responses={201: SubmissionSerializer}
    )
    @action(detail=True, methods=["post"])
    def submissions(self, request, pk=None):
        data = SubmissionInputSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        row = services.submit_work(request.user, self.get_object(), data.validated_data)
        return Response(SubmissionSerializer(row).data, status=201)

    @extend_schema(responses=dict)
    @action(detail=True, methods=["get"])
    def status(self, request, pk=None):
        work = self.get_object()
        query = work.submissions.all()
        if work.owner_id != request.user.pk or not IsContentReviewer().has_permission(
            request, self
        ):
            query = query.filter(owner=request.user)
        latest = query.first()
        return Response(
            {
                "id": work.pk,
                "status": work.status,
                "due_at": work.due_at,
                "submission_open": work.status != "archived"
                and (
                    not work.due_at or work.allow_late or work.due_at >= timezone.now()
                ),
                "submissions_count": query.count(),
                "latest_submission": latest.pk if latest else None,
                "latest_status": latest.status if latest else None,
            }
        )


class AssignmentViewSet(WorkViewSet):
    queryset = Assignment.objects.all()
    serializer_class = AssignmentSerializer


class ProjectViewSet(WorkViewSet):
    queryset = Project.objects.all()
    serializer_class = ProjectSerializer

    @extend_schema(request=ProjectGenerateSerializer, responses=dict)
    @action(detail=False, methods=["post"])
    def generate(self, request):
        from .generation import generate_project

        data = ProjectGenerateSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        row = generate_project(request.user, data.validated_data, request)
        return Response(self.generation_data(row))

    @staticmethod
    def generation_data(row):
        return {
            "id": row.pk,
            "request_id": row.request_id,
            "state": row.state,
            "error_code": row.error_code,
            "project": ProjectSerializer(row.project).data if row.project_id else None,
        }

    @extend_schema(responses=dict)
    @action(
        detail=False,
        methods=["get"],
        url_path=r"generations/(?P<request_id>[0-9a-f-]{36})",
    )
    def generation_status(self, request, request_id=None):
        key = serializers.UUIDField().run_validation(request_id)
        owned = ProjectGeneration.objects.filter(owner=request.user)
        row = owned.filter(request_id=key).first() or get_object_or_404(owned, pk=key)
        if row.state == "running" and row.deadline <= timezone.now():
            from .generation import fail_generation

            fail_generation(row.pk, "generation_expired")
            row.refresh_from_db()
        return Response(self.generation_data(row))


class SubmissionViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = Submission.objects.all()
    serializer_class = SubmissionSerializer
    throttle_scope = "ai"

    def get_throttles(self):
        return super().get_throttles() + (
            [ScopedRateThrottle()] if self.action == "feedback" else []
        )

    def get_queryset(self):
        scope = Q(owner=self.request.user)
        if IsContentReviewer().has_permission(self.request, self):
            scope |= Q(assignment__owner=self.request.user) | Q(
                project__owner=self.request.user
            )
        query = (
            Submission.objects.filter(scope)
            .select_related("assignment", "project")
            .prefetch_related("feedback")
        )
        for field in ["assignment", "project"]:
            if self.request.query_params.get(field):
                value = serializers.UUIDField().run_validation(
                    self.request.query_params[field]
                )
                query = query.filter(**{field + "_id": value})
        return query

    @extend_schema(
        request=FeedbackInputSerializer, responses=CourseworkFeedbackSerializer
    )
    @action(detail=True, methods=["post"])
    def feedback(self, request, pk=None):
        data = FeedbackInputSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        row = services.feedback(
            request.user, self.get_object(), data.validated_data, request
        )
        return Response(CourseworkFeedbackSerializer(row).data)

    @extend_schema(responses={(200, "application/octet-stream"): bytes})
    @action(
        detail=True,
        methods=["get"],
        url_path=r"documents/(?P<document_id>[0-9a-f-]{36})/download",
    )
    def download(self, request, pk=None, document_id=None):
        row = self.get_object()
        doc = get_object_or_404(
            row.documents.all(), pk=serializers.UUIDField().run_validation(document_id)
        )
        if not scan_cleared(doc):
            raise PermissionDenied(
                "Attachment is unavailable until scanning completes."
            )
        try:
            stream = private_storage().open(doc.storage_key, "rb")
        except FileNotFoundError:
            raise Http404("Attachment unavailable.") from None
        result = FileResponse(
            stream,
            as_attachment=True,
            filename=doc.name,
            content_type="application/octet-stream",
        )
        result["Cache-Control"] = "private, no-store"
        result["X-Content-Type-Options"] = "nosniff"
        return result


class ProjectSubmissionViewSet(SubmissionViewSet):
    http_method_names = ["get", "patch", "post", "head", "options"]

    def get_queryset(self):
        return super().get_queryset().filter(project__isnull=False)

    @extend_schema(request=SubmissionEditSerializer, responses=SubmissionSerializer)
    def partial_update(self, request, pk=None):
        self.get_object()
        data = SubmissionEditSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        row = services.edit_submission(request.user, pk, data.validated_data)
        return Response(SubmissionSerializer(row).data)
