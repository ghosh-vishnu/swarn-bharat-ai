import uuid
from datetime import timedelta
from decimal import Decimal

import pytest
from django.utils import timezone
from rest_framework.exceptions import ValidationError
from rest_framework.test import APIClient

from ai_tutor.services import Conflict
from assessments.models import Assessment, Attempt, Question
from assessments.services import (
    autosave,
    practice,
    public_questions,
    review_question,
    snapshot,
    start,
    submit,
    validate_generated,
    validate_question,
)
from reporting.analytics import progress

pytestmark = pytest.mark.django_db


@pytest.fixture
def question(phase2):
    return Question.objects.create(
        topic=phase2["topic"],
        author=phase2["author"],
        kind="mcq",
        difficulty="beginner",
        text="Which value represents a vector?",
        options=["Numbers", "A file"],
        correct_answer=0,
        explanation="Vectors contain numbers.",
        marks=2,
        sources=[
            {"title": "Original", "license": "Original", "attribution": "Academy"}
        ],
    )


def publish(question, users):
    review_question(users["author"], question.pk, "submit")
    return review_question(users["reviewer"], question.pk, "publish")


def assessment(question, users):
    q = publish(question, users)
    return Assessment.objects.create(
        owner=users["admin"],
        title="Test",
        kind="mock",
        duration_seconds=60,
        negative_marks=Decimal("0.5"),
        questions=[snapshot(q)],
        published=True,
    )


def test_independent_review_and_hidden_answers(phase2, question):
    users = phase2
    review_question(users["author"], question.pk, "submit")
    with pytest.raises(Conflict):
        review_question(users["author"], question.pk, "publish")
    review_question(users["reviewer"], question.pk, "publish")
    client = APIClient()
    client.force_authenticate(users["student"])
    data = client.get("/api/v1/questions").data["results"][0]
    assert "correct_answer" not in data and "explanation" not in data
    assert (
        client.patch(
            f"/api/v1/admin/questions/{question.pk}", {"text": "Changed"}
        ).status_code
        == 403
    )


def test_scoring_and_idempotency(phase2, question):
    users = phase2
    a = assessment(question, users)
    key = uuid.uuid4()
    attempt = start(users["student"], a.pk, key)
    assert start(users["student"], a.pk, key).pk == attempt.pk
    assert "correct_answer" not in public_questions(attempt.questions)[0]
    response = autosave(users["student"], attempt.pk, question.pk, 0, True, 1)
    assert (
        autosave(users["student"], attempt.pk, question.pk, 0, True, 1).pk
        == response.pk
    )
    with pytest.raises(Conflict):
        autosave(users["student"], attempt.pk, question.pk, 1, False, 1)
    result = submit(users["student"], attempt.pk).result
    assert result["score"] == "2.00" and result["correct"] == 1
    assert submit(users["student"], attempt.pk).result == result
    assert autosave(users["student"], attempt.pk, question.pk, 1, False, 2) is None


def test_timeout_uses_saved_answer_and_snapshot_penalty(phase2, question):
    users = phase2
    a = assessment(question, users)
    attempt = start(users["student"], a.pk, uuid.uuid4())
    autosave(users["student"], attempt.pk, question.pk, 1, False, 1)
    a.negative_marks = 99
    a.save()
    Attempt.objects.filter(pk=attempt.pk).update(
        deadline=timezone.now() - timedelta(seconds=1)
    )
    assert autosave(users["student"], attempt.pk, question.pk, 0, False, 2) is None
    attempt.refresh_from_db()
    assert attempt.result["score"] == "-0.50" and attempt.result["expired"]


def test_unanswered_and_no_result_before_submission(phase2, question):
    users = phase2
    a = assessment(question, users)
    attempt = start(users["student"], a.pk, uuid.uuid4())
    client = APIClient()
    client.force_authenticate(users["student"])
    assert client.get(f"/api/v1/tests/{attempt.pk}/result").status_code == 409
    client.force_authenticate(users["author"])
    assert client.get(f"/api/v1/tests/{attempt.pk}").status_code == 404
    assert submit(users["student"], attempt.pk).result["unanswered"] == 1


@pytest.mark.parametrize(
    "options,answer",
    [(["same", "same"], 0), (["a", "b"], True), (["a", "b"], 2), (["a"], 0)],
)
def test_invalid_mcq_schema(options, answer):
    with pytest.raises(ValidationError):
        validate_question(
            {
                "text": "Q",
                "kind": "mcq",
                "difficulty": "beginner",
                "options": options,
                "correct_answer": answer,
                "explanation": "E",
                "marks": 1,
            }
        )


def test_generated_duplicate_and_count_validation():
    q = {
        "text": "Q",
        "kind": "mcq",
        "difficulty": "beginner",
        "options": ["a", "b"],
        "correct_answer": 0,
        "explanation": "E",
        "marks": 1,
    }
    with pytest.raises(ValidationError):
        validate_generated({"questions": [q, q]}, 2, None)
    with pytest.raises(ValidationError):
        validate_generated({"questions": [q]}, 2, None)


def test_practice_evidence_and_recommendation(phase2, question, settings):
    users = phase2
    publish(question, users)
    for _ in range(3):
        practice(users["student"], question.pk, 1, uuid.uuid4())
    p = progress(users["student"])
    assert p["attempted_questions"] == 3 and p["accuracy_percent"] == 0
    assert p["weak_topics"][0]["topic_id"] == str(question.topic_id)
    assert p["recommendations"][0]["question_ids"] == [str(question.pk)]
    assert progress(users["author"])["attempted_questions"] == 0


def test_bulk_import_is_atomic(phase2, question):
    users = phase2
    client = APIClient()
    client.force_authenticate(users["author"])
    q = {
        "topic": str(question.topic_id),
        "kind": "mcq",
        "difficulty": "beginner",
        "text": "new",
        "options": ["a", "b"],
        "correct_answer": 0,
        "explanation": "E",
        "marks": "1",
        "sources": [],
    }
    result = client.post(
        "/api/v1/admin/questions/bulk-import",
        {"questions": [q, {**q, "text": "bad", "correct_answer": 99}]},
        format="json",
    )
    assert result.status_code == 400
    assert Question.objects.count() == 1


def test_quiz_generation_validates_output_and_replays(phase2, monkeypatch):
    import json

    from assessments.generation import generate_quiz
    from assessments.models import QuizGeneration

    monkeypatch.setattr("assessments.generation.prepare", lambda *a: None)
    value = {
        "text": "What is an embedding?",
        "kind": "mcq",
        "difficulty": "beginner",
        "options": ["A vector", "A password"],
        "correct_answer": 0,
        "explanation": "It represents input numerically.",
        "marks": 1,
    }
    calls = []

    def collect(*a):
        calls.append(1)
        return json.dumps({"questions": [value]})

    monkeypatch.setattr("assessments.generation.collect", collect)
    data = {
        "request_id": uuid.uuid4(),
        "title": "Quiz",
        "topic_id": phase2["topic"].pk,
        "difficulty": "beginner",
        "count": 1,
        "duration_seconds": 60,
        "language": "en",
    }
    job = generate_quiz(phase2["student"], data)
    assert (
        job.state == "completed"
        and job.assessment.generated
        and not job.assessment.published
    )
    assert generate_quiz(phase2["student"], data).pk == job.pk and len(calls) == 1
    with pytest.raises(Conflict):
        generate_quiz(phase2["student"], {**data, "count": 2})
    assert QuizGeneration.objects.count() == 1


def test_malformed_quiz_refunds_quota(phase2, monkeypatch):
    from assessments.generation import generate_quiz
    from subscriptions.models import CreditTransaction

    monkeypatch.setattr("assessments.generation.prepare", lambda *a: None)
    monkeypatch.setattr("assessments.generation.collect", lambda *a: '{"questions":[]}')
    data = {
        "request_id": uuid.uuid4(),
        "title": "Quiz",
        "topic_id": phase2["topic"].pk,
        "difficulty": "beginner",
        "count": 1,
        "duration_seconds": 60,
        "language": "en",
    }
    with pytest.raises(ValidationError):
        generate_quiz(phase2["student"], data)
    assert (
        CreditTransaction.objects.filter(
            user=phase2["student"], feature="quiz_generate", kind="refund"
        ).count()
        == 1
    )
    assert not Assessment.objects.exists()


def test_subject_quiz_rejects_wrong_topic_mapping(phase2, monkeypatch):
    import json

    from assessments.generation import generate_quiz

    monkeypatch.setattr("assessments.generation.prepare", lambda *a: None)
    value = {
        "text": "What is an embedding?",
        "topic_id": str(uuid.uuid4()),
        "kind": "mcq",
        "difficulty": "beginner",
        "options": ["A vector", "A password"],
        "correct_answer": 0,
        "explanation": "It represents input numerically.",
        "marks": 1,
    }
    monkeypatch.setattr(
        "assessments.generation.collect", lambda *a: json.dumps({"questions": [value]})
    )
    data = {
        "request_id": uuid.uuid4(),
        "title": "Quiz",
        "subject_id": phase2["subject"].pk,
        "difficulty": "beginner",
        "count": 1,
        "duration_seconds": 60,
        "language": "en",
    }
    with pytest.raises(ValidationError):
        generate_quiz(phase2["student"], data)


def test_editor_cannot_approve_own_changed_question(phase2, question):
    client = APIClient()
    client.force_authenticate(phase2["reviewer"])
    edited = client.patch(
        f"/api/v1/admin/questions/{question.pk}",
        {"explanation": "Edited explanation"},
        format="json",
    )
    assert edited.status_code == 200
    assert (
        client.post(
            f"/api/v1/admin/questions/{question.pk}/submit", {}, format="json"
        ).status_code
        == 200
    )
    assert (
        client.post(
            f"/api/v1/admin/questions/{question.pk}/publish", {}, format="json"
        ).status_code
        == 409
    )


@pytest.mark.django_db(transaction=True)
def test_concurrent_submissions_produce_one_stable_result(phase2, question):
    from concurrent.futures import ThreadPoolExecutor

    from django.db import close_old_connections

    users = phase2
    a = assessment(question, users)
    attempt = start(users["student"], a.pk, uuid.uuid4())
    autosave(users["student"], attempt.pk, question.pk, 0, False, 1)

    def work(_):
        close_old_connections()
        try:
            result = submit(users["student"], attempt.pk)
            return result.result, result.submitted_at
        finally:
            close_old_connections()

    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = list(pool.map(work, range(2)))
    assert first == second and first[0]["correct"] == 1
