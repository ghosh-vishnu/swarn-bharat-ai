"""One permission-filtered PostgreSQL query for paginated academic search."""

from django.conf import settings
from django.contrib.postgres.search import SearchQuery, SearchRank, SearchVector
from django.db.models import (
    CharField,
    F,
    OuterRef,
    Q,
    Subquery,
    TextField,
    UUIDField,
    Value,
)
from django.db.models.functions import Cast, Coalesce, Concat, Substr
from drf_spectacular.utils import extend_schema
from rest_framework import serializers
from rest_framework.pagination import PageNumberPagination
from rest_framework.views import APIView

from assessments.services import visible_questions
from documents.models import Chunk, Document

from .models import Subject, Topic, published_contents, visible_topic_ids

TYPES = [
    "all",
    "subject",
    "topic",
    "lesson",
    "question",
    "document",
    "resource",
    "code",
    "formula",
    "definition",
]


class SearchInputSerializer(serializers.Serializer):
    q = serializers.CharField(min_length=2, max_length=200)
    type = serializers.ChoiceField(choices=TYPES, default="all")
    subject = serializers.UUIDField(required=False)
    topic = serializers.UUIDField(required=False)
    mode = serializers.ChoiceField(choices=["text", "semantic"], default="text")


class SearchResultSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    type = serializers.CharField(source="result_type")
    title = serializers.CharField()
    snippet = serializers.CharField()
    subject = serializers.UUIDField(source="result_subject", allow_null=True)
    topic = serializers.UUIDField(source="result_topic", allow_null=True)
    score = serializers.FloatField()
    action_url = serializers.CharField()


class PaginatedSearchSerializer(serializers.Serializer):
    count = serializers.IntegerField()
    next = serializers.URLField(allow_null=True)
    previous = serializers.URLField(allow_null=True)
    results = SearchResultSerializer(many=True)


def clean_documents(user):
    scan = Q(scan_status="clean")
    if settings.DEBUG and settings.DOCUMENT_SCAN_BACKEND == "development":
        scan |= Q(scan_status="development_unscanned")
    return Document.objects.filter(scan, owner=user, state="completed")


def text_search(user, data):
    term = data["q"]
    query = SearchQuery(term, search_type="websearch", config="simple")
    null_uuid = Value(None, output_field=UUIDField())
    groups = []

    def add(qs, kind, title, text, subject, topic, route):
        if data["type"] not in ["all", kind]:
            return
        qs = qs.order_by().annotate(search_text=Cast(text, TextField()))
        qs = qs.annotate(vector=SearchVector(title, "search_text", config="simple"))
        qs = qs.filter(
            Q(vector=query)
            | Q(search_text__icontains=term)
            | Q(**{title + "__icontains": term})
        )
        if data.get("subject"):
            qs = (
                qs.filter(**{subject: data["subject"]})
                if isinstance(subject, str)
                else qs.none()
            )
        if data.get("topic"):
            qs = (
                qs.filter(**{topic: data["topic"]})
                if isinstance(topic, str)
                else qs.none()
            )
        qs = qs.annotate(
            result_type=Value(kind),
            result_title=F(title),
            snippet=Substr("search_text", 1, 400),
            result_subject=F(subject) if isinstance(subject, str) else subject,
            result_topic=F(topic) if isinstance(topic, str) else topic,
            score=SearchRank(F("vector"), query),
            action_url=Concat(Value(route), Cast("pk", CharField())),
        )
        groups.append(
            qs.values(
                "id",
                "result_type",
                "result_title",
                "snippet",
                "result_subject",
                "result_topic",
                "score",
                "action_url",
            )
        )

    add(
        Subject.objects.filter(is_active=True),
        "subject",
        "name",
        F("description"),
        "pk",
        null_uuid,
        "/api/v1/topics?subject=",
    )
    add(
        Topic.objects.filter(pk__in=visible_topic_ids()),
        "topic",
        "name",
        F("description"),
        "subject_id",
        "pk",
        "/api/v1/topics/",
    )
    contents = published_contents()
    for kind, field in [
        ("lesson", "explanation"),
        ("code", "code_examples"),
        ("formula", "formulas"),
        ("definition", "definitions"),
        ("resource", "sources"),
    ]:
        qs = contents
        if kind != "lesson":
            qs = qs.exclude(**{f"active_version__{field}": []})
        add(
            qs,
            kind,
            "active_version__title",
            F(f"active_version__{field}"),
            "topic__subject_id",
            "topic_id",
            "/api/v1/contents/",
        )
    add(
        visible_questions(),
        "question",
        "text",
        F("text"),
        "topic__subject_id",
        "topic_id",
        "/api/v1/questions/",
    )
    matches = Chunk.objects.filter(
        document_id=OuterRef("pk"),
        generation=OuterRef("generation"),
        text__icontains=term,
    ).order_by("position")
    docs = clean_documents(user).annotate(
        matching_text=Coalesce(Subquery(matches.values("text")[:1]), Value(""))
    )
    add(
        docs,
        "document",
        "name",
        F("matching_text"),
        "subject_id",
        "topic_id",
        "/api/v1/documents/",
    )
    if not groups:
        return Subject.objects.none().values("id")
    return (
        groups[0].union(*groups[1:], all=True).order_by("-score", "result_type", "id")
    )


class SearchView(APIView):
    @extend_schema(
        parameters=[SearchInputSerializer], responses=PaginatedSearchSerializer
    )
    def get(self, request):
        from django.shortcuts import get_object_or_404

        query = SearchInputSerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        data = query.validated_data
        if data.get("subject"):
            get_object_or_404(Subject, pk=data["subject"], is_active=True)
        if data.get("topic"):
            topic = get_object_or_404(
                Topic, pk=data["topic"], pk__in=visible_topic_ids()
            )
            if data.get("subject") and topic.subject_id != data["subject"]:
                raise serializers.ValidationError(
                    {"topic": "Topic does not belong to the selected subject."}
                )
        if data["mode"] == "semantic":
            from .semantic import semantic_search

            rows = semantic_search(request.user, data)
        else:
            rows = text_search(request.user, data)
        pagination = PageNumberPagination()
        page = pagination.paginate_queryset(rows, request)
        output = []
        for row in page:
            row["title"] = row.pop("result_title")
            output.append(SearchResultSerializer(row).data)
        return pagination.get_paginated_response(output)
