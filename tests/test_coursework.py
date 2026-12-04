import json
import uuid
from datetime import timedelta

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from ai_providers.models import TaskRoute
from coursework.models import Assignment, Submission
from documents.models import Document
from prompts.models import PromptTemplate, PromptVersion
from subscriptions.models import CreditTransaction

pytestmark = pytest.mark.django_db


def client(user):
    api = APIClient()
    api.force_authenticate(user)
    return api


@pytest.fixture
def work_setup(phase2, settings):
    settings.SUBSCRIPTIONS_ENFORCED = False
    for task in ["assignment", "project"]:
        template = PromptTemplate.objects.create(task=task, name=task)
        version = PromptVersion.objects.create(
            template=template,
            number=1,
            status="published",
            author=phase2["author"],
            reviewer=phase2["reviewer"],
            instructions="Teach at $level in $language. Sources: $context",
            variables=["level", "language", "context"],
            tested_at=timezone.now(),
            published_at=timezone.now(),
        )
        version.tested_fingerprint = version.fingerprint()
        version.save()
        template.active_version = version
        template.save()
        TaskRoute.objects.create(task=task, model=phase2["model"], priority=1)
    return phase2


def work(setup, kind="assignments", **changes):
    response = client(setup["author"]).post(
        "/api/v1/" + kind,
        {
            "title": "Vector work",
            "instructions": "Explain vector addition with examples.",
            "subject": str(setup["subject"].pk),
            "topic": str(setup["topic"].pk),
            "status": "published",
            "rubric": [
                {"id": "reasoning", "label": "Reasoning", "weight": 60},
                {"id": "examples", "label": "Examples", "weight": 40},
            ],
            **changes,
        },
        format="json",
    )
    assert response.status_code == 201, response.json()
    return response.json()["data"]


def submit(setup, parent, kind="assignments", **changes):
    body = {
        "request_id": str(uuid.uuid4()),
        "text": "My vector explanation.",
        **changes,
    }
    response = client(setup["student"]).post(
        f"/api/v1/{kind}/{parent['id']}/submissions", body, format="json"
    )
    assert response.status_code == 201, response.json()
    return response.json()["data"], body


def test_catalogue_private_work_and_owner_only_edits(work_setup):
    setup = work_setup
    api = client(setup["student"])
    assert (
        api.post(
            "/api/v1/assignments",
            {"title": "Not allowed", "instructions": "Task", "status": "published"},
            format="json",
        ).status_code
        == 400
    )
    private = api.post(
        "/api/v1/assignments",
        {"title": "My private assignment", "instructions": "Task"},
        format="json",
    ).json()["data"]
    assert (
        client(setup["author"]).get("/api/v1/assignments/" + private["id"]).status_code
        == 404
    )
    published = work(setup)
    assert api.get("/api/v1/assignments/" + published["id"]).status_code == 200
    assert (
        api.patch(
            "/api/v1/assignments/" + published["id"],
            {"title": "Unauthorized"},
            format="json",
        ).status_code
        == 404
    )


def test_submission_idempotence_deadline_late_and_status(work_setup):
    setup = work_setup
    parent = work(setup)
    row, body = submit(setup, parent)
    api = client(setup["student"])
    url = f"/api/v1/assignments/{parent['id']}/submissions"
    assert api.post(url, body, format="json").json()["data"]["id"] == row["id"]
    assert (
        api.post(url, {**body, "text": "Different"}, format="json").status_code == 409
    )
    assert (
        api.get(f"/api/v1/assignments/{parent['id']}/status").json()["data"][
            "latest_submission"
        ]
        == row["id"]
    )
    Assignment.objects.filter(pk=parent["id"]).update(
        due_at=timezone.now() - timedelta(seconds=1)
    )
    assert (
        api.post(
            url, {**body, "request_id": str(uuid.uuid4())}, format="json"
        ).status_code
        == 409
    )
    Assignment.objects.filter(pk=parent["id"]).update(allow_late=True)
    late, _ = submit(setup, parent)
    assert late["is_late"] is True


def test_project_draft_revision_submission_and_review_immutability(work_setup):
    setup = work_setup
    parent = work(setup, "projects")
    row, _ = submit(setup, parent, "projects", status="draft")
    api = client(setup["student"])
    url = "/api/v1/project-submissions/" + row["id"]
    changed = api.patch(
        url, {"revision": 1, "text": "Improved project draft"}, format="json"
    )
    assert changed.status_code == 200 and changed.json()["data"]["revision"] == 2
    assert (
        api.patch(
            url, {"revision": 1, "text": "Old version"}, format="json"
        ).status_code
        == 409
    )
    finalized = api.patch(url, {"revision": 2, "status": "submitted"}, format="json")
    assert finalized.status_code == 200 and finalized.json()["data"]["submitted_at"]
    assert (
        api.patch(
            url, {"revision": 3, "text": "Cannot edit final submission"}, format="json"
        ).status_code
        == 409
    )


def test_rubric_review_is_independent_authorized_and_idempotent(work_setup):
    setup = work_setup
    parent = work(setup)
    row, _ = submit(setup, parent)
    url = f"/api/v1/submissions/{row['id']}/feedback"
    body = {
        "kind": "human",
        "request_id": str(uuid.uuid4()),
        "revision": 1,
        "text": "Explain the last example more clearly.",
        "rubric_scores": [
            {"id": "reasoning", "score": 80},
            {"id": "examples", "score": 50},
        ],
    }
    assert client(setup["student"]).post(url, body, format="json").status_code == 403
    assert client(setup["reviewer"]).post(url, body, format="json").status_code == 404
    author = client(setup["author"])
    response = author.post(url, body, format="json")
    assert response.status_code == 200, response.json()
    assert response.json()["data"]["score"] == 68
    assert (
        author.post(url, body, format="json").json()["data"]["id"]
        == response.json()["data"]["id"]
    )
    assert (
        client(setup["student"])
        .get("/api/v1/submissions/" + row["id"])
        .json()["data"]["status"]
        == "reviewed"
    )


def test_submission_attachments_require_private_scanned_documents(work_setup):
    setup = work_setup
    parent = work(setup)
    doc = Document.objects.create(
        owner=setup["author"],
        name="private.txt",
        storage_key="private",
        file_type="txt",
        size=10,
        sha256="a" * 64,
        state="completed",
        scan_status="clean",
    )
    api = client(setup["student"])
    body = {"request_id": str(uuid.uuid4()), "text": "", "document_ids": [str(doc.pk)]}
    url = f"/api/v1/assignments/{parent['id']}/submissions"
    assert api.post(url, body, format="json").status_code == 400
    doc.owner = setup["student"]
    doc.scan_status = "pending"
    doc.save()
    assert api.post(url, body, format="json").status_code == 409
    doc.scan_status = "clean"
    doc.save()
    assert api.post(url, body, format="json").status_code == 201


def test_work_requirements_are_frozen_after_submissions(work_setup):
    parent = work(work_setup)
    submit(work_setup, parent)
    response = client(work_setup["author"]).patch(
        "/api/v1/assignments/" + parent["id"],
        {"instructions": "New requirements"},
        format="json",
    )
    assert response.status_code == 400


def test_ai_guidance_is_labeled_and_not_a_human_grade(work_setup, monkeypatch):
    setup = work_setup
    row, _ = submit(setup, work(setup))
    monkeypatch.setattr(
        "coursework.services.collect",
        lambda *args, **kwargs: "Consider an example and explain each step.",
    )
    body = {
        "request_id": str(uuid.uuid4()),
        "revision": 1,
        "kind": "ai",
        "mode": "guidance",
        "language": "en",
    }
    api = client(setup["student"])
    url = f"/api/v1/submissions/{row['id']}/feedback"
    result = api.post(url, body, format="json")
    assert result.status_code == 200, result.json()
    assert (
        result.json()["data"]["kind"] == "ai" and result.json()["data"]["score"] is None
    )
    assert (
        api.post(url, body, format="json").json()["data"]["id"]
        == result.json()["data"]["id"]
    )
    assert Submission.objects.get(pk=row["id"]).status == "submitted"
    assert (
        CreditTransaction.objects.filter(
            user=setup["student"], feature="assignment_assist", kind="consume"
        ).count()
        == 1
    )


def test_failed_ai_guidance_refunds_exactly_once(work_setup, monkeypatch):
    setup = work_setup
    row, _ = submit(setup, work(setup))

    def broken(*args, **kwargs):
        from common.generation import GenerationUnavailable

        raise GenerationUnavailable()

    monkeypatch.setattr("coursework.services.collect", broken)
    body = {"request_id": str(uuid.uuid4()), "revision": 1}
    api = client(setup["student"])
    url = f"/api/v1/submissions/{row['id']}/feedback"
    assert api.post(url, body, format="json").status_code == 503
    assert api.post(url, body, format="json").json()["data"]["state"] == "failed"
    assert (
        CreditTransaction.objects.filter(
            user=setup["student"], feature="assignment_assist", kind="refund"
        ).count()
        == 1
    )


def test_generated_project_schema_private_label_and_replay(work_setup, monkeypatch):
    setup = work_setup
    output = {
        "title": "Vector visualizer",
        "description": "Explore vectors",
        "instructions": "Build an editor, visualize addition and test examples.",
        "outcomes": ["Understand vector addition"],
        "rubric": [{"id": "correctness", "label": "Correctness", "weight": 100}],
    }
    monkeypatch.setattr(
        "coursework.generation.collect", lambda *args, **kwargs: json.dumps(output)
    )
    api = client(setup["student"])
    body = {
        "request_id": str(uuid.uuid4()),
        "goal": "Learn vectors",
        "topic_id": str(setup["topic"].pk),
        "difficulty": "beginner",
    }
    response = api.post("/api/v1/projects/generate", body, format="json")
    assert response.status_code == 200, response.json()
    project = response.json()["data"]["project"]
    assert project["ai_generated"] and project["status"] == "draft"
    assert (
        api.post("/api/v1/projects/generate", body, format="json").json()["data"][
            "project"
        ]["id"]
        == project["id"]
    )
    assert (
        client(setup["author"]).get("/api/v1/projects/" + project["id"]).status_code
        == 404
    )
    assert (
        api.get("/api/v1/projects/generations/" + body["request_id"]).json()["data"][
            "state"
        ]
        == "completed"
    )
