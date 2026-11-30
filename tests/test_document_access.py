import uuid

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from rest_framework.test import APIClient

from documents.models import Document, ProcessingJob

pytestmark = pytest.mark.django_db


def test_private_upload_status_and_preview(
    academy_users, settings, tmp_path, monkeypatch
):
    settings.STORAGES = {
        "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
        "documents": {
            "BACKEND": "django.core.files.storage.FileSystemStorage",
            "OPTIONS": {"location": str(tmp_path)},
        },
    }
    settings.SUBSCRIPTIONS_ENFORCED = False
    monkeypatch.setattr("documents.services.enqueue", lambda _: None)
    client = APIClient()
    client.force_authenticate(academy_users["student"])
    response = client.post(
        "/api/v1/documents",
        {"file": SimpleUploadedFile("lesson.txt", b"AI learning notes")},
        format="multipart",
    )
    assert response.status_code == 201
    document_id = response.data["id"]
    doc = Document.objects.get(pk=document_id)
    assert ProcessingJob.objects.filter(document=doc, state="pending").exists()
    assert client.get(f"/api/v1/documents/{document_id}/preview").status_code == 403
    client.force_authenticate(academy_users["author"])
    assert client.get(f"/api/v1/documents/{document_id}/status").status_code == 404
    assert (
        client.post(
            f"/api/v1/documents/{document_id}/ask",
            {"request_id": str(uuid.uuid4()), "question": "Read notes"},
            format="json",
        ).status_code
        == 404
    )
    assert client.get("/api/v1/documents").data["results"] == []


def test_dashboard_and_admin_permissions(academy_users):
    client = APIClient()
    client.force_authenticate(academy_users["student"])
    assert client.get("/api/v1/dashboard").status_code == 200
    assert client.get("/api/v1/admin/dashboard").status_code == 403
    client.force_authenticate(academy_users["admin"])
    assert client.get("/api/v1/admin/dashboard").status_code == 200
