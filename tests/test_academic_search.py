import uuid

import pytest
from rest_framework.test import APIClient

from assessments.models import Question
from documents.models import Chunk, Document
from knowledge.models import (
    AcademicEmbedding,
    ContentVersion,
    Subject,
    Topic,
    TopicRelation,
)

pytestmark = pytest.mark.django_db


def client_for(user):
    client = APIClient()
    client.force_authenticate(user)
    return client


@pytest.fixture
def catalog(phase2):
    version = phase2["version"]
    version.formulas = [
        {
            "title": "Cosine similarity",
            "expression": "cosine(a,b)",
            "explanation": "Compare embedding vectors.",
        }
    ]
    version.definitions = [
        {"term": "Embedding", "definition": "Representation using vectors."}
    ]
    version.code_examples = [
        {
            "language": "python",
            "code": "vectors = [1, 2]",
            "description": "Vector example",
        }
    ]
    version.save()
    q = Question.objects.create(
        topic=phase2["topic"],
        author=phase2["author"],
        reviewer=phase2["reviewer"],
        status="published",
        kind="mcq",
        text="Which vectors represent embeddings?",
        options=["A", "B"],
        correct_answer=0,
        explanation="A",
        marks=1,
    )

    def doc(owner, scan="clean", name="Private vectors"):
        result = Document.objects.create(
            owner=owner,
            name=name,
            storage_key="test-only",
            file_type="txt",
            size=20,
            sha256="a" * 64,
            state="completed",
            scan_status=scan,
            subject=phase2["subject"],
            topic=phase2["topic"],
            embedding_model="test-search",
            embedding_dimensions=3,
        )
        Chunk.objects.create(
            document=result,
            generation=result.generation,
            position=0,
            page=1,
            heading="",
            text="Private vectors explain embeddings.",
            embedding=[1, 0, 0],
        )
        return result

    own, other, unscanned = (
        doc(phase2["student"]),
        doc(phase2["author"]),
        doc(phase2["student"], "pending"),
    )
    return {
        **phase2,
        "question": q,
        "doc": own,
        "other_doc": other,
        "unscanned": unscanned,
    }


def test_unified_search_returns_only_reviewed_and_owned_sources(catalog):
    client = client_for(catalog["student"])
    response = client.get("/api/v1/search?q=vectors")
    assert response.status_code == 200, response.data
    results = response.data["results"]
    assert {"lesson", "question", "document", "code", "definition", "formula"} <= {
        r["type"] for r in results
    }
    docs = {r["id"] for r in results if r["type"] == "document"}
    assert docs == {str(catalog["doc"].pk)}
    assert all("correct_answer" not in r for r in results)
    assert all("storage_key" not in r for r in results)
    assert APIClient().get("/api/v1/search?q=vectors").status_code == 401


def test_search_validates_filters_and_never_exposes_drafts_or_archives(catalog):
    client = client_for(catalog["student"])
    for params in [
        {},
        {"q": "x"},
        {"q": "test", "type": "unknown"},
        {"q": "test", "subject": "bad"},
    ]:
        assert client.get("/api/v1/search", params).status_code == 400
    draft = ContentVersion.objects.create(
        content=catalog["content"],
        number=2,
        author=catalog["author"],
        title="Secret unpublished",
        explanation="Hidden vectors",
        status="draft",
    )
    assert client.get("/api/v1/search?q=unpublished").data["count"] == 0
    assert draft.status == "draft"
    response = client.get(
        "/api/v1/search",
        {"q": "vectors", "type": "question", "subject": str(catalog["subject"].pk)},
    )
    assert response.status_code == 200 and response.data["count"] == 1
    assert response.data["results"][0]["type"] == "question"
    other = Subject.objects.create(name="Other", slug="other")
    assert (
        client.get(
            "/api/v1/search",
            {
                "q": "vectors",
                "subject": str(other.pk),
                "topic": str(catalog["topic"].pk),
            },
        ).status_code
        == 400
    )
    catalog["subject"].is_active = False
    catalog["subject"].save()
    assert client.get("/api/v1/search?q=vectors&type=lesson").data["count"] == 0


def test_semantic_search_uses_compatible_vectors_and_private_document_scope(
    catalog, settings, monkeypatch
):
    settings.EMBEDDING_MODEL = "test-search"
    settings.EMBEDDING_DIMENSIONS = 3
    settings.EMBEDDING_API_KEY = "unit-test-only"
    monkeypatch.setattr(
        "knowledge.semantic.embed", lambda texts, **kwargs: [[1, 0, 0] for _ in texts]
    )
    AcademicEmbedding.objects.create(
        version=catalog["version"],
        model_name="test-search",
        dimensions=3,
        input_hash="a" * 64,
        embedding=[1, 0, 0],
    )
    client = client_for(catalog["student"])
    response = client.get(
        "/api/v1/search", {"q": "meaningfully related", "mode": "semantic"}
    )
    assert response.status_code == 200, response.data
    assert {r["type"] for r in response.data["results"]} == {"lesson", "document"}
    assert {r["id"] for r in response.data["results"] if r["type"] == "document"} == {
        str(catalog["doc"].pk)
    }
    catalog["content"].is_active = False
    catalog["content"].save()
    assert (
        client.get(
            "/api/v1/search", {"q": "meaning", "mode": "semantic", "type": "lesson"}
        ).data["count"]
        == 0
    )
    settings.EMBEDDING_API_KEY = ""
    assert (
        client.get("/api/v1/search", {"q": "meaning", "mode": "semantic"}).status_code
        == 503
    )


def test_graph_recommendations_quality_and_version_comparison(catalog):
    client = client_for(catalog["student"])
    related = Topic.objects.create(
        subject=catalog["subject"], name="Cosine", slug="cosine", node_type="chapter"
    )
    TopicRelation.objects.create(
        source=catalog["topic"], target=related, kind="related"
    )
    graph = client.get("/api/v1/knowledge-graph", {"topic": str(catalog["topic"].pk)})
    assert graph.status_code == 200, graph.data
    assert {str(n["id"]) for n in graph.data["nodes"]} == {
        str(related.pk),
        str(catalog["topic"].pk),
    }
    assert graph.data["edges"][0]["kind"] == "related"
    assert (
        client.get(f"/api/v1/topics/{catalog['topic'].pk}/recommendations").status_code
        == 200
    )
    assert client.get("/api/v1/admin/content-quality").status_code == 403
    admin = client_for(catalog["reviewer"])
    quality = admin.get("/api/v1/admin/content-quality")
    assert quality.status_code == 200
    assert any(
        r["status"] == "missing_reviewed_content" for r in quality.data["results"]
    )
    draft = ContentVersion.objects.create(
        content=catalog["content"],
        number=2,
        author=catalog["author"],
        title="Revised",
        explanation="Updated explanation",
    )
    compared = admin.get(
        f"/api/v1/admin/content-versions/{draft.pk}/compare",
        {"against": str(catalog["version"].pk)},
    )
    assert compared.status_code == 200 and "explanation" in compared.data["changes"]
    assert (
        client.get(
            f"/api/v1/admin/content-versions/{draft.pk}/compare",
            {"against": str(catalog["version"].pk)},
        ).status_code
        == 403
    )


def test_tutor_style_content_grounding_and_conversation_domain_is_immutable(catalog):
    client = client_for(catalog["student"])
    response = client.post(
        "/api/v1/ai/chat",
        {
            "request_id": str(uuid.uuid4()),
            "message": "Give me a hint",
            "mode": "knowledge",
            "content_id": str(catalog["content"].pk),
            "answer_style": "hint",
        },
        format="json",
    )
    assert response.status_code == 200, response.data
    assert "Do not reveal the final solution" in catalog["calls"][-1][1]
    assert "cosine(a,b)" in catalog["calls"][-1][1]
    conversation = response.data["conversation"]
    other = Subject.objects.create(name="Other", slug="other")
    update = client.patch(
        f"/api/v1/conversations/{conversation}",
        {"subject": str(other.pk), "saved": True},
        format="json",
    )
    assert update.status_code == 200
    assert str(update.data["subject"]) == str(catalog["subject"].pk)
    assert update.data["saved"] is True


def test_search_pagination_and_indexing_are_stable_and_idempotent(
    catalog, settings, monkeypatch
):
    from knowledge.semantic import index_academic_content

    settings.EMBEDDING_MODEL = "test-search"
    settings.EMBEDDING_DIMENSIONS = 3
    calls = []

    def embed(texts, **kwargs):
        calls.extend(texts)
        return [[1, 0, 0] for _ in texts]

    monkeypatch.setattr("knowledge.semantic.embed", embed)
    assert index_academic_content() == 2
    assert index_academic_content() == 0
    assert len(calls) == 2
    for i in range(30):
        Question.objects.create(
            topic=catalog["topic"],
            author=catalog["author"],
            reviewer=catalog["reviewer"],
            status="published",
            kind="mcq",
            text=f"Vectors question {i}",
            options=["A", "B"],
            correct_answer=0,
            explanation="A",
            marks=1,
        )
    client = client_for(catalog["student"])
    first = client.get("/api/v1/search?q=vectors&type=question").data
    second = client.get("/api/v1/search?q=vectors&type=question&page=2").data
    assert first["count"] == 31 and first["next"] is not None
    assert not {row["id"] for row in first["results"]} & {
        row["id"] for row in second["results"]
    }


def test_library_hides_internal_review_notes_and_unavailable_prerequisites(catalog):
    hidden = Topic.objects.create(
        subject=catalog["subject"], name="Hidden", slug="hidden", is_active=False
    )
    catalog["topic"].prerequisites.add(hidden)
    catalog["version"].review_note = "Internal editorial discussion"
    catalog["version"].save()
    client = client_for(catalog["student"])
    topic = client.get(f"/api/v1/topics/{catalog['topic'].pk}")
    assert topic.data["prerequisites"] == []
    version = client.get(f"/api/v1/contents/{catalog['content'].pk}").data["version"]
    assert "review_note" not in version and "reviewer" not in version


def test_search_and_catalog_schema_match_paginated_transport(catalog):
    schema = (
        client_for(catalog["student"])
        .get("/api/v1/schema", HTTP_ACCEPT="application/vnd.oai.openapi+json")
        .data
    )
    response = schema["paths"]["/api/v1/search"]["get"]["responses"]["200"]["content"][
        "application/json"
    ]["schema"]
    assert "data" in response["properties"]
    assert "q" in {
        parameter["name"]
        for parameter in schema["paths"]["/api/v1/search"]["get"]["parameters"]
    }
    assert "against" in {
        parameter["name"]
        for parameter in schema["paths"]["/api/v1/admin/content-versions/{id}/compare"][
            "get"
        ]["parameters"]
    }
