from django.db import transaction
from django.shortcuts import get_object_or_404
from drf_spectacular.utils import extend_schema
from rest_framework import generics, serializers, viewsets
from rest_framework.decorators import action
from rest_framework.filters import SearchFilter
from rest_framework.response import Response

from common.permissions import IsContentReviewer
from common.views import RevisionViewSet, uuid_filter

from . import serializers as s
from .catalog import (
    ComparisonQuerySerializer,
    ComparisonResponseSerializer,
    RecommendationsResponseSerializer,
)
from .models import (
    ContentVersion,
    LearningContent,
    Subject,
    Topic,
    TopicRelation,
    published_contents,
    visible_topic_ids,
)
from .services import save_taxonomy


class SubjectListView(generics.ListAPIView):
    serializer_class = s.SubjectSerializer
    queryset = Subject.objects.filter(is_active=True)
    filter_backends = [SearchFilter]
    search_fields = ["name", "description"]


class TopicViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = Topic.objects.none()
    serializer_class = s.PublicTopicSerializer
    filter_backends = [SearchFilter]
    search_fields = ["name", "description"]

    def get_queryset(self):
        queryset = Topic.objects.filter(pk__in=visible_topic_ids()).prefetch_related(
            "prerequisites"
        )
        if "difficulty" in self.request.query_params:
            difficulty = serializers.ChoiceField(
                choices=Topic.Difficulty.choices
            ).run_validation(self.request.query_params["difficulty"])
            queryset = queryset.filter(difficulty=difficulty)
        return uuid_filter(
            queryset,
            self.request.query_params,
            {"subject": "subject_id", "parent": "parent_id"},
        )

    @extend_schema(responses=RecommendationsResponseSerializer)
    @action(detail=True, methods=['get'])
    def recommendations(self, request, pk=None):
        from .catalog import topic_recommendations
        return Response(topic_recommendations(self.get_object(), request.user))


class PublishedContentViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = s.PublishedContentSerializer
    filter_backends = [SearchFilter]
    search_fields = [
        "active_version__title",
        "active_version__description",
        "active_version__explanation",
        "active_version__tags",
    ]

    def get_queryset(self):
        queryset = uuid_filter(
            published_contents().order_by("-updated_at", "id"),
            self.request.query_params,
            {"topic": "topic_id", "subject": "topic__subject_id"},
        )
        if "difficulty" in self.request.query_params:
            difficulty = serializers.ChoiceField(
                choices=Topic.Difficulty.choices
            ).run_validation(self.request.query_params["difficulty"])
            queryset = queryset.filter(topic__difficulty=difficulty)
        if "tag" in self.request.query_params:
            tag = serializers.CharField(max_length=60).run_validation(
                self.request.query_params["tag"]
            )
            queryset = queryset.filter(active_version__tags__contains=[tag])
        return queryset


class TaxonomyAdminViewSet(viewsets.ModelViewSet):
    permission_classes = [IsContentReviewer]
    http_method_names = ["get", "post", "patch", "delete", "head", "options"]

    def perform_create(self, serializer):
        serializer.instance = save_taxonomy(
            self.queryset.model, serializer.validated_data.copy()
        )

    def perform_update(self, serializer):
        serializer.instance = save_taxonomy(
            self.queryset.model, serializer.validated_data.copy(), serializer.instance
        )

    def perform_destroy(self, instance):
        save_taxonomy(type(instance), {"is_active": False}, instance)


class SubjectAdminViewSet(TaxonomyAdminViewSet):
    serializer_class = s.SubjectSerializer
    queryset = Subject.objects.all()


class TopicAdminViewSet(TaxonomyAdminViewSet):
    serializer_class = s.TopicSerializer
    queryset = Topic.objects.select_related("subject", "parent").prefetch_related(
        "prerequisites"
    )


class ContentAdminViewSet(viewsets.ModelViewSet):
    permission_classes = [IsContentReviewer]
    serializer_class = s.ContentSerializer
    queryset = LearningContent.objects.select_related(
        "topic", "active_version"
    ).order_by("-created_at", "id")
    http_method_names = ["get", "post", "patch", "delete", "head", "options"]

    def perform_update(self, serializer):
        if (
            "topic" in serializer.validated_data
            and serializer.validated_data["topic"].pk != serializer.instance.topic_id
        ):
            from rest_framework.exceptions import ValidationError

            raise ValidationError(
                "Content cannot be moved between topics; create a new content item."
            )
        serializer.save()

    def perform_destroy(self, instance):
        instance.is_active = False
        instance.save(update_fields=["is_active", "updated_at"])


class ContentVersionViewSet(RevisionViewSet):
    serializer_class = s.ContentVersionSerializer
    parent_field = "content"
    queryset = ContentVersion.objects.select_related(
        "content", "author", "reviewer"
    ).order_by("-created_at", "-id")

    def get_queryset(self):
        return uuid_filter(
            super().get_queryset(), self.request.query_params, {"content": "content_id"}
        )

    @extend_schema(parameters=[ComparisonQuerySerializer], responses=ComparisonResponseSerializer)
    @action(detail=True, methods=['get'])
    def compare(self, request, pk=None):
        from .catalog import compare_versions
        against_id = serializers.UUIDField().run_validation(request.query_params.get('against'))
        return Response(compare_versions(self.get_object(), get_object_or_404(self.get_queryset(), pk=against_id)))


class TopicRelationViewSet(viewsets.ModelViewSet):
    permission_classes = [IsContentReviewer]
    serializer_class = s.TopicRelationSerializer
    queryset = TopicRelation.objects.select_related('source', 'target')
    http_method_names = ['get', 'post', 'patch', 'delete', 'head', 'options']

    @transaction.atomic
    def perform_create(self, serializer):
        from reporting.services import audit
        row = serializer.save()
        audit(self.request.user, 'topic_relation.create', row)

    @transaction.atomic
    def perform_update(self, serializer):
        from reporting.services import audit
        row = serializer.save()
        audit(self.request.user, 'topic_relation.update', row)

    @transaction.atomic
    def perform_destroy(self, instance):
        from reporting.services import audit
        audit(self.request.user, 'topic_relation.delete', instance)
        instance.delete()
