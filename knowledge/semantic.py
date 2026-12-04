import hashlib
import json
from uuid import uuid4

import requests
from django.conf import settings
from django.db import DatabaseError
from django.db.models import F
from pgvector.django import CosineDistance

from assessments.services import visible_questions
from common.generation import GenerationUnavailable
from documents.embeddings import embed
from documents.models import Chunk
from documents.parsers import ProcessingError
from usage.services import complete_reservation, reserve

from .models import AcademicEmbedding, published_contents
from .search import clean_documents


def index_academic_content():
    """Index immutable reviewed versions only; an interrupted run is safe to resume."""
    count = 0
    for kind, rows in [
        ("version", published_contents().values_list("active_version", flat=True)),
        ("question", visible_questions()),
    ]:
        if kind == "version":
            from .models import ContentVersion

            rows = ContentVersion.objects.filter(pk__in=rows)
        for row in rows.iterator(chunk_size=100):
            text = (
                json.dumps(
                    {
                        "title": row.title,
                        "explanation": row.explanation,
                        "code": row.code_examples,
                        "formulas": row.formulas,
                        "definitions": row.definitions,
                        "resources": row.sources,
                    },
                    ensure_ascii=False,
                )
                if kind == "version"
                else row.text
            )
            digest = hashlib.sha256(text.encode()).hexdigest()
            if AcademicEmbedding.objects.filter(
                **{kind: row},
                input_hash=digest,
                model_name=settings.EMBEDDING_MODEL,
                dimensions=settings.EMBEDDING_DIMENSIONS,
            ).exists():
                continue
            vector = embed([text], user=row.author)[0]
            AcademicEmbedding.objects.update_or_create(
                **{kind: row},
                defaults={
                    "input_hash": digest,
                    "model_name": settings.EMBEDDING_MODEL,
                    "dimensions": settings.EMBEDDING_DIMENSIONS,
                    "embedding": vector,
                },
            )
            count += 1
    return count


def semantic_search(user, data):
    if not settings.EMBEDDING_MODEL or not settings.EMBEDDING_API_KEY:
        raise GenerationUnavailable(
            "Configure the embedding provider and build the academic search index first."
        )
    window = reserve(user)
    success = False
    try:
        vector = embed([data["q"]], user=user, request_id=uuid4())[0]
        rows = []
        contents = published_contents()
        questions = visible_questions()
        docs = clean_documents(user)
        if data.get("subject"):
            contents = contents.filter(topic__subject_id=data["subject"])
            questions = questions.filter(topic__subject_id=data["subject"])
            docs = docs.filter(subject_id=data["subject"])
        if data.get("topic"):
            contents = contents.filter(topic_id=data["topic"])
            questions = questions.filter(topic_id=data["topic"])
            docs = docs.filter(topic_id=data["topic"])
        base = AcademicEmbedding.objects.filter(
            model_name=settings.EMBEDDING_MODEL,
            dimensions=settings.EMBEDDING_DIMENSIONS,
        )
        if data["type"] != "document":
            matches = base.filter(
                version_id__in=contents.values("active_version")
            ).select_related("version__content__topic")
            for entry in matches.annotate(
                distance=CosineDistance("embedding", vector)
            ).order_by("distance", "pk")[:100]:
                version = entry.version
                content = version.content
                kind = (
                    data["type"]
                    if data["type"] not in ["all", "subject", "topic", "question"]
                    else "lesson"
                )
                if data["type"] == "question":
                    continue
                field = {
                    "lesson": "explanation",
                    "code": "code_examples",
                    "formula": "formulas",
                    "definition": "definitions",
                    "resource": "sources",
                }[kind]
                value = getattr(version, field)
                if not value:
                    continue
                result_id, title, url = (
                    content.pk,
                    version.title,
                    f"/api/v1/contents/{content.pk}",
                )
                if data["type"] == "subject":
                    kind, result_id, title, url = (
                        "subject",
                        content.topic.subject_id,
                        content.topic.subject.name,
                        f"/api/v1/topics?subject={content.topic.subject_id}",
                    )
                elif data["type"] == "topic":
                    kind, result_id, title, url = (
                        "topic",
                        content.topic_id,
                        content.topic.name,
                        f"/api/v1/topics/{content.topic_id}",
                    )
                rows.append(
                    {
                        "id": result_id,
                        "result_type": kind,
                        "result_title": title,
                        "snippet": str(value)[:400],
                        "result_subject": content.topic.subject_id,
                        "result_topic": content.topic_id,
                        "score": 1 - entry.distance,
                        "action_url": url,
                    }
                )
        if data["type"] in ["all", "question"]:
            for entry in (
                base.filter(question__in=questions)
                .select_related("question__topic")
                .annotate(distance=CosineDistance("embedding", vector))
                .order_by("distance", "pk")[:100]
            ):
                question = entry.question
                rows.append(
                    {
                        "id": question.pk,
                        "result_type": "question",
                        "result_title": question.text[:200],
                        "snippet": question.text[:400],
                        "result_subject": question.topic.subject_id,
                        "result_topic": question.topic_id,
                        "score": 1 - entry.distance,
                        "action_url": f"/api/v1/questions/{question.pk}",
                    }
                )
        if data["type"] in ["all", "document"]:
            chunks = Chunk.objects.filter(
                document__in=docs,
                generation=F("document__generation"),
                document__embedding_model=settings.EMBEDDING_MODEL,
                document__embedding_dimensions=settings.EMBEDDING_DIMENSIONS,
            )
            for chunk in (
                chunks.select_related("document")
                .annotate(distance=CosineDistance("embedding", vector))
                .order_by("distance", "pk")[:100]
            ):
                doc = chunk.document
                rows.append(
                    {
                        "id": doc.pk,
                        "result_type": "document",
                        "result_title": doc.name,
                        "snippet": f"Page {chunk.page}: {chunk.text[:380]}",
                        "result_subject": doc.subject_id,
                        "result_topic": doc.topic_id,
                        "score": 1 - chunk.distance,
                        "action_url": f"/api/v1/documents/{doc.pk}",
                    }
                )
        rows.sort(key=lambda row: (-row["score"], row["result_type"], str(row["id"])))
        seen, output = set(), []
        for row in rows:
            key = (row["result_type"], row["id"])
            if key not in seen and row["score"] >= settings.SEARCH_MIN_SIMILARITY:
                seen.add(key)
                output.append(row)
        success = True
        return output[:100]
    except GenerationUnavailable:
        raise
    except (
        ProcessingError,
        requests.RequestException,
        DatabaseError,
        ValueError,
        TypeError,
        KeyError,
        IndexError,
    ):
        raise GenerationUnavailable(
            "Semantic search is temporarily unavailable; check embedding configuration and index compatibility."
        ) from None
    finally:
        complete_reservation(window, success)
