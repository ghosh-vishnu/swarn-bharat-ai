import uuid
from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.db import transaction
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from ai_tutor.services import Conflict
from knowledge.models import visible_topic_ids
from subscriptions.services import consume

from .models import Assessment, Attempt, PracticeAnswer, Question, Response


def validate_question(value):
    required = {
        "text",
        "kind",
        "difficulty",
        "options",
        "correct_answer",
        "explanation",
        "marks",
    }
    if not isinstance(value, dict) or required - set(value):
        raise ValidationError("Question fields are incomplete.")
    if value["kind"] not in {"mcq", "short", "descriptive", "technical"} or value[
        "difficulty"
    ] not in {"beginner", "intermediate", "advanced"}:
        raise ValidationError("Invalid question type/difficulty.")
    if any(
        not isinstance(value[k], str) or not value[k].strip() or len(value[k]) > 12000
        for k in ["text", "explanation"]
    ):
        raise ValidationError("Question and explanation must contain bounded text.")
    try:
        marks = Decimal(str(value["marks"]))
        if (
            not marks.is_finite()
            or marks <= 0
            or marks > 10000
            or marks.as_tuple().exponent < -2
        ):
            raise ValueError
    except (ValueError, ArithmeticError):
        raise ValidationError(
            "Marks must be positive with at most two decimal places."
        ) from None
    options = value["options"]
    if value["kind"] == "mcq":
        if (
            not isinstance(options, list)
            or not 2 <= len(options) <= 8
            or any(
                not isinstance(o, str) or not o.strip() or len(o) > 4000
                for o in options
            )
            or len({o.strip().casefold() for o in options}) != len(options)
        ):
            raise ValidationError("MCQ needs 2–8 distinct text options.")
        if type(value["correct_answer"]) is not int or not 0 <= value[
            "correct_answer"
        ] < len(options):
            raise ValidationError("Correct answer must be an option index.")
    elif (
        options
        or not isinstance(value["correct_answer"], str)
        or not value["correct_answer"].strip()
    ):
        raise ValidationError("Non-MCQ questions need a text answer and no options.")
    return value


def visible_questions():
    return Question.objects.filter(
        status="published", topic_id__in=visible_topic_ids()
    ).select_related("topic__subject")


def snapshot(question):
    return {
        "id": str(question.pk),
        "topic_id": str(question.topic_id),
        "subject_id": str(question.topic.subject_id),
        "kind": question.kind,
        "difficulty": question.difficulty,
        "text": question.text,
        "options": question.options,
        "correct_answer": question.correct_answer,
        "explanation": question.explanation,
        "marks": str(question.marks),
    }


def public_questions(questions):
    return [
        {k: v for k, v in q.items() if k not in {"correct_answer", "explanation"}}
        for q in questions
    ]


@transaction.atomic
def review_question(actor, question_id, decision, note=""):
    q = get_object_or_404(Question.objects.select_for_update(), pk=question_id)
    if decision == "submit":
        if q.status not in {"draft", "rejected"}:
            raise Conflict("Only drafts/rejected questions can be submitted.")
        validate_question(
            {
                k: getattr(q, k)
                for k in [
                    "text",
                    "kind",
                    "difficulty",
                    "options",
                    "correct_answer",
                    "explanation",
                    "marks",
                ]
            }
        )
        q.status = "review"
    else:
        if q.status != "review" or actor.pk == q.author_id:
            raise Conflict("Independent review of a submitted question is required.")
        if decision == "publish" and not q.sources:
            raise ValidationError("Publication requires source/usage-rights metadata.")
        if decision == "reject" and not note.strip():
            raise ValidationError("Rejection requires a reason.")
        q.status = "published" if decision == "publish" else "rejected"
        q.reviewer = actor
        q.review_note = note
    q.save()
    from reporting.services import audit

    audit(actor, "question." + decision, q)
    return q


@transaction.atomic
def start(user, assessment_id, request_id):
    get_user_model().objects.select_for_update().get(pk=user.pk)
    old = Attempt.objects.filter(owner=user, request_id=request_id).first()
    if old:
        if old.assessment_id != assessment_id:
            raise Conflict("Request key belongs to a different assessment.")
        return old
    a = get_object_or_404(Assessment, pk=assessment_id)
    if not a.published and a.owner_id != user.pk:
        raise ValidationError("Assessment is unavailable.")
    if not a.questions or any(q["kind"] != "mcq" for q in a.questions):
        raise ValidationError("Timed assessment requires objective questions.")
    consume(user, "assessment", request_id)
    return Attempt.objects.create(
        owner=user,
        assessment=a,
        request_id=request_id,
        deadline=timezone.now() + timedelta(seconds=a.duration_seconds),
        questions=a.questions,
        negative_marks=a.negative_marks,
    )


def _submit(attempt):
    if attempt.state == "submitted":
        return attempt
    responses = {str(r.question_id): r.answer for r in attempt.responses.all()}
    correct = incorrect = unanswered = 0
    score = Decimal(0)
    total = Decimal(0)
    details = []
    for q in attempt.questions:
        answer = responses.get(q["id"])
        total += Decimal(q["marks"])
        ok = answer == q["correct_answer"] if answer is not None else None
        if ok is None:
            unanswered += 1
        elif ok:
            correct += 1
            score += Decimal(q["marks"])
        else:
            incorrect += 1
            score -= attempt.negative_marks
        details.append({**q, "answer": answer, "correct": ok})
    attempt.state = "submitted"
    attempt.submitted_at = timezone.now()
    attempt.result = {
        "score": str(score),
        "total_marks": str(total),
        "correct": correct,
        "incorrect": incorrect,
        "unanswered": unanswered,
        "questions": details,
        "expired": timezone.now() >= attempt.deadline,
    }
    attempt.save(update_fields=["state", "submitted_at", "result", "updated_at"])
    return attempt


@transaction.atomic
def submit(user, attempt_id):
    a = get_object_or_404(
        Attempt.objects.select_for_update(),
        owner=user,
        pk=attempt_id,
    )
    return _submit(a)


@transaction.atomic
def autosave(user, attempt_id, question_id, answer, marked, revision):
    a = get_object_or_404(
        Attempt.objects.select_for_update(),
        owner=user,
        pk=attempt_id,
    )
    if a.state != "running" or timezone.now() >= a.deadline:
        _submit(a)
        return None
    question = next((q for q in a.questions if q["id"] == str(question_id)), None)
    if not question:
        raise ValidationError("Question does not belong to this attempt.")
    if answer is not None and (
        type(answer) is not int or not 0 <= answer < len(question["options"])
    ):
        raise ValidationError("Invalid option index.")
    response = Response.objects.filter(attempt=a, question_id=question_id).first()
    if (
        response
        and revision == response.revision
        and response.answer == answer
        and response.marked_for_review == marked
    ):
        return response
    if revision != (response.revision + 1 if response else 1):
        raise Conflict("Stale response revision. Reload before saving.")
    if response is None:
        response = Response(attempt=a, question_id=question_id)
    response.answer = answer
    response.marked_for_review = marked
    response.revision = revision
    response.save()
    return response


@transaction.atomic
def practice(user, question_id, answer, request_id):
    get_user_model().objects.select_for_update().get(pk=user.pk)
    old = PracticeAnswer.objects.filter(owner=user, request_id=request_id).first()
    if old:
        if old.question_id != question_id or old.answer != answer:
            raise Conflict("Request key reused with another answer.")
        return old
    q = get_object_or_404(visible_questions(), pk=question_id)
    if q.kind == "mcq" and (
        type(answer) is not int or not 0 <= answer < len(q.options)
    ):
        raise ValidationError("Invalid option index.")
    if q.kind != "mcq" and (
        not isinstance(answer, str) or not answer.strip() or len(answer) > 12000
    ):
        raise ValidationError("A bounded text answer is required.")
    consume(user, "assessment", request_id)
    return PracticeAnswer.objects.create(
        owner=user,
        question=q,
        topic=q.topic,
        answer=answer,
        request_id=request_id,
        correct=answer == q.correct_answer if q.kind == "mcq" else None,
    )


def validate_generated(payload, count, topic):
    if (
        not isinstance(payload, dict)
        or set(payload) != {"questions"}
        or not isinstance(payload["questions"], list)
        or len(payload["questions"]) != count
    ):
        raise ValidationError("AI returned an invalid quiz schema or question count.")
    questions = []
    seen = set()
    for value in payload["questions"]:
        validate_question(value)
        normalized = " ".join(value["text"].casefold().split())
        if value["kind"] != "mcq" or normalized in seen:
            raise ValidationError("Generated quiz must contain distinct MCQs.")
        seen.add(normalized)
        questions.append(
            {
                k: value[k]
                for k in [
                    "text",
                    "kind",
                    "difficulty",
                    "options",
                    "correct_answer",
                    "explanation",
                    "marks",
                ]
            }
            | {
                "id": str(uuid.uuid4()),
                "topic_id": str(topic.pk) if topic else None,
                "subject_id": str(topic.subject_id) if topic else None,
                "marks": str(value["marks"]),
            }
        )
    return questions
