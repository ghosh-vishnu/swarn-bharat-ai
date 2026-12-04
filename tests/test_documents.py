import uuid

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from rest_framework.test import APIClient

from documents.models import Chunk, Document
from documents.services import upload
from documents.tasks import process_document

pytestmark = pytest.mark.django_db


@pytest.fixture
def document_setup(settings, tmp_path, monkeypatch, phase2):
    settings.STORAGES = {
        "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
        "documents": {
            "BACKEND": "django.core.files.storage.FileSystemStorage",
            "OPTIONS": {"location": str(tmp_path)},
        },
    }
    settings.SUBSCRIPTIONS_ENFORCED = False
    settings.EMBEDDING_MODEL = "test-embedding"
    settings.EMBEDDING_DIMENSIONS = 3
    monkeypatch.setattr("documents.services.enqueue", lambda _: None)
    monkeypatch.setattr("documents.tasks.scan", lambda _: "clean")
    monkeypatch.setattr(
        "documents.tasks.embed", lambda texts, **kwargs: [[1, 0, 0] for _ in texts]
    )


def test_upload_processing_and_owner_isolation(academy_users, document_setup):
    user = academy_users["student"]
    doc = upload(
        user, SimpleUploadedFile("lesson.txt", b"AI uses vectors to represent data.")
    )
    process_document.run(str(doc.jobs.get().pk))
    doc.refresh_from_db()
    assert doc.state == "completed" and doc.scan_status == "clean"
    assert doc.chunks.count() == 1
    client = APIClient()
    client.force_authenticate(academy_users["author"])
    assert client.get(f"/api/v1/documents/{doc.pk}/status").status_code == 404
    assert (
        client.post(
            f"/api/v1/documents/{doc.pk}/ask",
            {"request_id": str(uuid.uuid4()), "question": "AI?"},
            format="json",
        ).status_code
        == 404
    )


def test_processing_failed_scan_never_embeds(
    academy_users, document_setup, monkeypatch
):
    from documents.parsers import ProcessingError

    def infected(_):
        raise ProcessingError("malware_detected")

    monkeypatch.setattr("documents.tasks.scan", infected)
    doc = upload(academy_users["student"], SimpleUploadedFile("lesson.txt", b"AI data"))
    process_document.run(str(doc.jobs.get().pk))
    doc.refresh_from_db()
    assert (
        doc.state == "failed"
        and doc.scan_status == "infected"
        and not doc.chunks.exists()
    )


def test_vector_retrieval_is_document_scoped(
    academy_users, document_setup, monkeypatch
):
    from documents.rag import retrieve

    docs = []
    for user in [academy_users["student"], academy_users["author"]]:
        doc = upload(user, SimpleUploadedFile("lesson.txt", b"Vectors represent data."))
        process_document.run(str(doc.jobs.get().pk))
        doc.refresh_from_db()
        docs.append(doc)
    monkeypatch.setattr("documents.rag.embed", lambda *a, **k: [[1, 0, 0]])
    chunks = retrieve(docs[0], "Vectors?")
    assert len(chunks) == 1 and chunks[0].document_id == docs[0].pk


def test_document_answer_citation_validation_and_replay(
    academy_users, document_setup, monkeypatch
):
    from documents.rag import answer

    user = academy_users["student"]
    doc = upload(user, SimpleUploadedFile("lesson.txt", b"Vectors represent data."))
    process_document.run(str(doc.jobs.get().pk))
    doc.refresh_from_db()
    monkeypatch.setattr("documents.rag.embed", lambda *a, **k: [[1, 0, 0]])
    calls = []

    def generate(*a, **k):
        calls.append(1)
        return "Vectors represent data. [S1]"

    monkeypatch.setattr("documents.rag.collect", generate)
    data = {
        "request_id": uuid.uuid4(),
        "question": "What do vectors represent?",
        "language": "en",
    }
    first = answer(user, doc.pk, data)
    second = answer(user, doc.pk, data)
    assert first.pk == second.pk and len(calls) == 1 and first.sources[0]["page"] == 1


def test_cleanup_removes_original_chunks_and_saved_references(
    academy_users, document_setup, monkeypatch
):
    from documents.services import delete
    from documents.storage import private_storage
    from documents.tasks import cleanup_document
    from workspace.models import StudyItem

    user = academy_users["student"]
    doc = upload(user, SimpleUploadedFile("lesson.txt", b"Vectors represent data."))
    process_document.run(str(doc.jobs.get().pk))
    doc.refresh_from_db()
    key = doc.storage_key
    StudyItem.objects.create(
        owner=user, kind="document", document=doc, title="Saved document"
    )
    monkeypatch.setattr("documents.tasks.cleanup_document.delay", lambda _: None)
    delete(user, doc.pk)
    cleanup_document.run(str(doc.pk))
    assert (
        not Document.objects.filter(pk=doc.pk).exists()
        and not Chunk.objects.filter(document_id=doc.pk).exists()
    )
    assert (
        not private_storage().exists(key)
        and not StudyItem.objects.filter(owner=user).exists()
    )
