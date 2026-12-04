import pytest
from django.core.management import call_command
from rest_framework.exceptions import ValidationError

from common.review import edit_revision, new_revision, transition
from knowledge.models import ContentVersion, Subject, Topic
from knowledge.services import save_taxonomy

from .conftest import authenticated

pytestmark = pytest.mark.django_db


def test_students_only_see_published_versions(phase2):
    client = authenticated(phase2["student"])
    revision = new_revision(
        phase2["content"],
        ContentVersion,
        "content",
        phase2["author"],
        {
            "title": "Unreviewed new lesson",
            "explanation": "Draft explanation",
            "sources": phase2["version"].sources,
        },
    )
    response = client.get("/api/v1/contents")
    assert response.status_code == 200
    assert response.data["results"][0]["version"]["title"] == phase2["version"].title
    assert "Unreviewed" not in str(response.data)
    assert client.get("/api/v1/admin/content-versions").status_code == 403
    assert client.get("/api/v1/topics?subject=invalid").status_code == 400
    assert client.get("/api/v1/topics/not-a-uuid").status_code == 404
    assert client.get("/api/v1/contents?search=embeddings").data["count"] == 1
    assert revision.status == "draft"


def test_review_rejection_publish_and_rollback(phase2):
    parent = phase2["content"]
    revision = new_revision(
        parent,
        ContentVersion,
        "content",
        phase2["author"],
        {
            "title": "New verified lesson",
            "explanation": "Embeddings lesson",
            "sources": phase2["version"].sources,
            "ai_generated": True,
        },
    )
    transition(revision, "content", phase2["author"], "submit")
    with pytest.raises(ValidationError):
        transition(revision, "content", phase2["author"], "publish")
    with pytest.raises(ValidationError):
        edit_revision(
            revision, phase2["author"], {"explanation": "Changed during review"}
        )
    transition(revision, "content", phase2["reviewer"], "reject", "Needs examples")
    revision = edit_revision(
        revision,
        phase2["author"],
        {"explanation": "Reviewed explanation with examples"},
    )
    transition(revision, "content", phase2["author"], "submit")
    revision = transition(revision, "content", phase2["reviewer"], "publish")
    parent.refresh_from_db()
    assert parent.active_version_id == revision.pk
    with pytest.raises(ValidationError):
        edit_revision(revision, phase2["reviewer"], {"title": "Overwrite"})
    transition(phase2["version"], "content", phase2["reviewer"], "rollback")
    parent.refresh_from_db()
    assert parent.active_version_id == phase2["version"].pk


def test_taxonomy_cycle_and_cross_subject_validation(phase2):
    root = phase2["topic"]
    child = save_taxonomy(
        Topic,
        {"subject": root.subject, "parent": root, "name": "Child", "slug": "child"},
    )
    with pytest.raises(ValidationError):
        save_taxonomy(Topic, {"parent": child}, root)
    save_taxonomy(Topic, {"prerequisites": [root]}, child)
    with pytest.raises(ValidationError):
        save_taxonomy(Topic, {"prerequisites": [child]}, root)
    other = Subject.objects.create(name="Other", slug="other")
    with pytest.raises(ValidationError):
        save_taxonomy(Topic, {"subject": other}, root)
    with pytest.raises(ValidationError):
        save_taxonomy(
            Topic, {"subject": other, "parent": root, "name": "Bad", "slug": "bad"}
        )


def test_hiding_parent_hides_descendants_and_content(phase2):
    root = phase2["topic"]
    child = Topic.objects.create(
        subject=root.subject, parent=root, name="Child", slug="child"
    )
    phase2["content"].topic = child
    phase2["content"].save()
    root.is_active = False
    root.save()
    client = authenticated(phase2["student"])
    assert client.get(f"/api/v1/topics/{child.pk}").status_code == 404
    assert client.get("/api/v1/contents").data["count"] == 0


def test_content_api_cannot_bypass_review(phase2):
    author = authenticated(phase2["author"])
    response = author.post(
        "/api/v1/admin/content-versions",
        {
            "content": str(phase2["content"].pk),
            "title": "Draft",
            "explanation": "Original text",
            "sources": phase2["version"].sources,
            "status": "published",
            "number": 999,
        },
        format="json",
    )
    assert response.status_code == 201, response.data
    assert response.data["status"] == "draft" and response.data["number"] == 2
    version_id = response.data["id"]
    assert (
        author.post(
            f"/api/v1/admin/content-versions/{version_id}/submit", {}, format="json"
        ).status_code
        == 200
    )
    assert (
        author.post(
            f"/api/v1/admin/content-versions/{version_id}/publish", {}, format="json"
        ).status_code
        == 400
    )
    reviewer = authenticated(phase2["reviewer"])
    assert (
        reviewer.post(
            f"/api/v1/admin/content-versions/{version_id}/publish", {}, format="json"
        ).status_code
        == 200
    )


def test_seed_is_idempotent_and_does_not_publish(academy_users):
    call_command("seed_phase2", author=academy_users["author"].email)
    call_command("seed_phase2", author=academy_users["author"].email)
    from prompts.models import PromptTemplate, PromptVersion

    assert Subject.objects.count() == 14
    from ai_providers.models import Task
    assert set(PromptTemplate.objects.values_list('task', flat=True)) == set(Task.values)
    assert PromptTemplate.objects.count() == PromptVersion.objects.count() == len(Task)
    assert 'evidence_refs' in PromptVersion.objects.get(template__task=Task.PROFILE).instructions
    assert PromptTemplate.objects.filter(active_version__isnull=False).count() == 0
