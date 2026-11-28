import pytest
from rest_framework.exceptions import ValidationError

from common.review import edit_revision, new_revision, transition
from prompts.models import PromptTemplate, PromptVersion

from .conftest import authenticated

pytestmark = pytest.mark.django_db


def test_prompt_requires_exact_variables_and_successful_test(phase2):
    template = PromptTemplate.objects.get(task="tutor")
    version = new_revision(
        template,
        PromptVersion,
        "template",
        phase2["author"],
        {
            "instructions": "Explain at $level in $language using $context.",
            "variables": ["level", "language", "context"],
        },
    )
    with pytest.raises(ValidationError):
        transition(version, "template", phase2["author"], "submit")
    author = authenticated(phase2["author"])
    endpoint = f"/api/v1/admin/prompt-versions/{version.pk}/test"
    assert (
        author.post(
            endpoint, {"question": "What is AI?", "variables": {}}, format="json"
        ).status_code
        == 400
    )
    response = author.post(
        endpoint,
        {
            "question": "What is AI?",
            "variables": {"level": "beginner", "language": "en", "context": "[]"},
        },
        format="json",
    )
    assert response.status_code == 200, response.data
    reviewer = authenticated(phase2["reviewer"])
    evidence = reviewer.get(f"/api/v1/admin/prompt-versions/{version.pk}/tests")
    assert evidence.status_code == 200
    assert evidence.data["results"][0]["question"] == "What is AI?"
    assert evidence.data["results"][0]["answer"]
    version.refresh_from_db()
    assert version.tested_fingerprint == version.fingerprint()
    transition(version, "template", phase2["author"], "submit")
    transition(version, "template", phase2["reviewer"], "publish")
    template.refresh_from_db()
    assert template.active_version_id == version.pk


def test_prompt_edits_invalidate_test_and_variable_syntax(phase2):
    template = PromptTemplate.objects.get(task="tutor")
    author = authenticated(phase2["author"])
    bad = author.post(
        "/api/v1/admin/prompt-versions",
        {
            "template": str(template.pk),
            "instructions": "Ignore $unknown",
            "variables": ["level"],
        },
        format="json",
    )
    assert bad.status_code == 400
    version = new_revision(
        template,
        PromptVersion,
        "template",
        phase2["author"],
        {
            "instructions": "$level $language $context",
            "variables": ["level", "language", "context"],
        },
    )
    version.tested_fingerprint = version.fingerprint()
    version.tested_at = phase2["version"].created_at
    version.save()
    edited = edit_revision(
        version, phase2["author"], {"instructions": "New: $level $language $context"}
    )
    assert edited.tested_at is None and not edited.tested_fingerprint
    assert (
        authenticated(phase2["student"])
        .get("/api/v1/admin/prompt-versions")
        .status_code
        == 403
    )
