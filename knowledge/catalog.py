import difflib

from django.db.models import Count, Q
from drf_spectacular.utils import extend_schema
from rest_framework import serializers
from rest_framework.response import Response
from rest_framework.views import APIView

from common.permissions import IsContentReviewer

from .models import (
    Topic,
    TopicRelation,
    published_contents,
    visible_topic_ids,
)
from .serializers import PublicTopicSerializer, PublishedContentSerializer


class GraphQuerySerializer(serializers.Serializer):
    subject = serializers.UUIDField(required=False)
    topic = serializers.UUIDField(required=False)
    depth = serializers.IntegerField(min_value=1, max_value=4, default=2)


class GraphResponseSerializer(serializers.Serializer):
    nodes = serializers.ListField(child=serializers.DictField())
    edges = serializers.ListField(child=serializers.DictField())
    truncated = serializers.BooleanField()


class ComparisonQuerySerializer(serializers.Serializer):
    against = serializers.UUIDField()


class ComparisonResponseSerializer(serializers.Serializer):
    from_version = serializers.UUIDField()
    to_version = serializers.UUIDField()
    changes = serializers.DictField()
    explanation_diff = serializers.ListField(child=serializers.CharField())


class RecommendationsResponseSerializer(serializers.Serializer):
    topics = serializers.ListField(child=serializers.DictField())
    contents = PublishedContentSerializer(many=True)
    method = serializers.CharField()


class KnowledgeGraphView(APIView):
    serializer_class = GraphResponseSerializer

    @extend_schema(parameters=[GraphQuerySerializer])
    def get(self, request):
        from django.shortcuts import get_object_or_404

        query = GraphQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        data = query.validated_data
        qs = Topic.objects.filter(pk__in=visible_topic_ids()).prefetch_related(
            "prerequisites"
        )
        if data.get("subject"):
            qs = qs.filter(subject_id=data["subject"])
        if data.get("topic"):
            focus = get_object_or_404(qs, pk=data["topic"])
            allowed = {focus.pk}
            frontier = allowed.copy()
            for _ in range(data["depth"]):
                adjacent = set(
                    qs.filter(
                        Q(parent_id__in=frontier)
                        | Q(prerequisites__id__in=frontier)
                        | Q(required_by__id__in=frontier)
                        | Q(outgoing_relations__target_id__in=frontier)
                        | Q(incoming_relations__source_id__in=frontier)
                        | Q(pk__in=qs.filter(pk__in=frontier).values("parent_id"))
                    ).values_list("pk", flat=True)
                )
                frontier = adjacent - allowed
                allowed.update(adjacent)
                if len(allowed) > 500:
                    break
            qs = qs.filter(pk__in=allowed)
        rows = list(qs.order_by("position", "pk")[:501])
        truncated = len(rows) > 500
        rows = rows[:500]
        ids = {row.pk for row in rows}
        edges = []
        for row in rows:
            if row.parent_id in ids:
                edges.append(
                    {
                        "source": str(row.parent_id),
                        "target": str(row.pk),
                        "kind": "contains",
                    }
                )
            for prerequisite in row.prerequisites.all():
                if prerequisite.pk in ids:
                    edges.append(
                        {
                            "source": str(prerequisite.pk),
                            "target": str(row.pk),
                            "kind": "prerequisite",
                        }
                    )
        edges += [
            {
                "source": str(row.source_id),
                "target": str(row.target_id),
                "kind": row.kind,
            }
            for row in TopicRelation.objects.filter(
                source_id__in=ids, target_id__in=ids
            )
        ]
        return Response(
            {
                "nodes": PublicTopicSerializer(rows, many=True).data,
                "edges": edges,
                "truncated": truncated,
            }
        )


class QualityResponseSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    name = serializers.CharField()
    published_items = serializers.IntegerField()
    status = serializers.CharField()
    coverage = serializers.DictField()
    quality_flags = serializers.ListField(child=serializers.CharField())


class PaginatedQualitySerializer(serializers.Serializer):
    count = serializers.IntegerField()
    next = serializers.URLField(allow_null=True)
    previous = serializers.URLField(allow_null=True)
    results = QualityResponseSerializer(many=True)


class ContentQualityView(APIView):
    permission_classes = [IsContentReviewer]
    serializer_class = PaginatedQualitySerializer

    @extend_schema(parameters=[GraphQuerySerializer])
    def get(self, request):
        from rest_framework.pagination import PageNumberPagination

        query = GraphQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        qs = Topic.objects.filter(pk__in=visible_topic_ids()).annotate(
            published_items=Count(
                "contents",
                filter=Q(
                    contents__is_active=True,
                    contents__active_version__status="published",
                ),
            )
        )
        published = Q(
            contents__is_active=True, contents__active_version__status="published"
        )
        for field in ["sources", "code_examples", "formulas", "definitions"]:
            qs = qs.annotate(
                **{
                    f"{field}_count": Count(
                        "contents",
                        filter=published
                        & ~Q(**{f"contents__active_version__{field}": []}),
                    )
                }
            )
        if query.validated_data.get("subject"):
            qs = qs.filter(subject_id=query.validated_data["subject"])
        qs = qs.order_by("position", "pk")
        pagination = PageNumberPagination()
        rows = pagination.paginate_queryset(qs, request)
        return pagination.get_paginated_response(
            [
                {
                    "id": row.pk,
                    "name": row.name,
                    "published_items": row.published_items,
                    "status": "covered"
                    if row.published_items
                    else "missing_reviewed_content",
                    "coverage": {
                        field: getattr(row, field + "_count")
                        for field in [
                            "sources",
                            "code_examples",
                            "formulas",
                            "definitions",
                        ]
                    },
                    "quality_flags": (
                        ["missing_reviewed_content"] if not row.published_items else []
                    )
                    + (
                        ["missing_source_metadata"]
                        if row.sources_count < row.published_items
                        else []
                    ),
                }
                for row in rows
            ]
        )


def compare_versions(current, against):
    if current.content_id != against.content_id:
        raise serializers.ValidationError(
            {"against": "Compare versions of the same content item."}
        )
    fields = [
        "title",
        "description",
        "explanation",
        "code_examples",
        "formulas",
        "definitions",
        "tags",
        "sources",
        "ai_generated",
    ]
    changes = {}
    for field in fields:
        before, after = getattr(against, field), getattr(current, field)
        if before != after:
            changes[field] = {"before": before, "after": after}
    return {
        "from_version": against.pk,
        "to_version": current.pk,
        "changes": changes,
        "explanation_diff": list(
            difflib.unified_diff(
                against.explanation.splitlines(),
                current.explanation.splitlines(),
                fromfile=f"v{against.number}",
                tofile=f"v{current.number}",
                lineterm="",
            )
        ),
    }


def topic_recommendations(topic, user):
    related = set(
        topic.prerequisites.filter(pk__in=visible_topic_ids()).values_list(
            "pk", flat=True
        )
    )
    related.update(
        TopicRelation.objects.filter(
            source=topic, target_id__in=visible_topic_ids()
        ).values_list("target_id", flat=True)
    )
    from reporting.analytics import progress

    weak = {row["topic_id"] for row in progress(user, topic.subject)["weak_topics"]}
    return {
        "topics": [
            {
                "id": row.pk,
                "name": row.name,
                "reason": "Practice evidence suggests revision."
                if str(row.pk) in weak
                else "Prerequisite or explicitly related topic.",
            }
            for row in Topic.objects.filter(pk__in=related).order_by("position", "pk")[
                :20
            ]
        ],
        "contents": PublishedContentSerializer(
            published_contents().filter(topic=topic)[:10], many=True
        ).data,
        "method": "Reviewed relationships, published content and answered-question evidence; no inferred skill claims.",
    }
