from drf_spectacular.utils import extend_schema
from rest_framework import viewsets
from rest_framework.decorators import action
from rest_framework.response import Response

from common.permissions import IsContentReviewer
from common.views import RevisionViewSet, uuid_filter

from . import serializers as s
from .models import PromptTemplate, PromptVersion
from .services import test_version


class TemplateViewSet(viewsets.ModelViewSet):
    permission_classes = [IsContentReviewer]
    serializer_class = s.TemplateSerializer
    queryset = PromptTemplate.objects.select_related("active_version").order_by("task")
    http_method_names = ["get", "post", "patch", "delete", "head", "options"]

    def perform_update(self, serializer):
        from rest_framework.exceptions import ValidationError

        if (
            "task" in serializer.validated_data
            and serializer.validated_data["task"] != serializer.instance.task
        ):
            raise ValidationError("A prompt template cannot change task.")
        serializer.save()

    def perform_destroy(self, instance):
        instance.is_active = False
        instance.save(update_fields=["is_active", "updated_at"])


class PromptVersionViewSet(RevisionViewSet):
    serializer_class = s.PromptVersionSerializer
    parent_field = "template"
    queryset = PromptVersion.objects.select_related(
        "template", "author", "reviewer"
    ).order_by("-created_at", "-id")

    def get_queryset(self):
        return uuid_filter(
            super().get_queryset(),
            self.request.query_params,
            {"template": "template_id"},
        )

    @extend_schema(
        request=s.PromptTestSerializer, responses=s.PromptTestResultSerializer
    )
    @action(detail=True, methods=["post"])
    def test(self, request, pk=None):
        serializer = s.PromptTestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        return Response(
            test_version(self.get_object(), request.user, **serializer.validated_data)
        )

    @extend_schema(responses=s.PromptTestHistorySerializer(many=True))
    @action(detail=True, methods=["get"])
    def tests(self, request, pk=None):
        version = self.get_object()
        page = self.paginate_queryset(version.test_results.all())
        return self.get_paginated_response(
            s.PromptTestHistorySerializer(page, many=True).data
        )
