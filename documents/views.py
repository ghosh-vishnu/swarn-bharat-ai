from django.http import FileResponse
from drf_spectacular.utils import extend_schema
from rest_framework import mixins, viewsets
from rest_framework.decorators import action
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle

from common.permissions import IsAcademyAdmin

from . import services
from .models import Document
from .rag import answer
from .serializers import (
    AnswerSerializer,
    AskSerializer,
    DocumentSerializer,
    SummarySerializer,
    UploadSerializer,
)
from .storage import private_storage


class DocumentViewSet(
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    mixins.DestroyModelMixin,
    viewsets.GenericViewSet,
):
    serializer_class = DocumentSerializer
    queryset = Document.objects.all()
    parser_classes = [MultiPartParser, FormParser]
    throttle_scope = "ai"

    def get_throttles(self):
        if self.action in {"ask", "summary", "create", "upload", "reprocess"}:
            return super().get_throttles() + [ScopedRateThrottle()]
        return super().get_throttles()

    def get_queryset(self):
        return Document.objects.filter(owner=self.request.user).exclude(
            state="deleting"
        )

    @extend_schema(request=UploadSerializer, responses={201: DocumentSerializer})
    @action(
        detail=False,
        methods=["post"],
        parser_classes=[MultiPartParser, FormParser],
        url_path="upload",
    )
    def upload(self, request):
        serializer = UploadSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        doc = services.upload(request.user, serializer.validated_data["file"])
        return Response(DocumentSerializer(doc).data, status=201)

    @extend_schema(request=UploadSerializer, responses={201: DocumentSerializer})
    def create(self, request):
        return self.upload(request)

    @action(detail=True, methods=["get"])
    def status(self, request, pk=None):
        return Response(DocumentSerializer(self.get_object()).data)

    @extend_schema(responses={(200, "application/octet-stream"): bytes})
    @action(detail=True, methods=["get"])
    def preview(self, request, pk=None):
        doc = self.get_object()
        if not services.scan_cleared(doc):
            from rest_framework.exceptions import PermissionDenied

            raise PermissionDenied(
                "Preview unavailable until document passes scanning."
            )
        response = FileResponse(
            private_storage().open(doc.storage_key, "rb"),
            as_attachment=True,
            filename=doc.name,
            content_type="application/octet-stream",
        )
        response["Cache-Control"] = "private, no-store"
        response["X-Content-Type-Options"] = "nosniff"
        return response

    @action(detail=True, methods=["post"])
    def reprocess(self, request, pk=None):
        return Response(
            DocumentSerializer(services.reprocess(request.user, pk)).data, status=202
        )

    @extend_schema(request=AskSerializer, responses=AnswerSerializer)
    @action(detail=True, methods=["post"], parser_classes=[JSONParser])
    def ask(self, request, pk=None):
        serializer = AskSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        return Response(
            AnswerSerializer(answer(request.user, pk, serializer.validated_data)).data
        )

    @extend_schema(request=SummarySerializer, responses=AnswerSerializer)
    @action(detail=True, methods=["post"], parser_classes=[JSONParser])
    def summary(self, request, pk=None):
        serializer = SummarySerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        return Response(
            AnswerSerializer(
                answer(request.user, pk, serializer.validated_data, summary=True)
            ).data
        )

    @action(detail=True, methods=["get"])
    def messages(self, request, pk=None):
        page = self.paginate_queryset(self.get_object().answers.all())
        return self.get_paginated_response(AnswerSerializer(page, many=True).data)

    def perform_destroy(self, instance):
        services.delete(self.request.user, instance.pk)


class DocumentMonitorViewSet(
    mixins.ListModelMixin, mixins.RetrieveModelMixin, viewsets.GenericViewSet
):
    permission_classes = [IsAcademyAdmin]
    serializer_class = DocumentSerializer
    queryset = Document.objects.all()
