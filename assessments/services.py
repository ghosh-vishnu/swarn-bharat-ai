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
    if value["kind"] not in {"mcq", "short", "descriptive", "numerical", "technical"} or value[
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
        or len(value['correct_answer']) > 12000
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
    if decision not in {'submit', 'publish', 'reject'}:
        raise ValidationError('Invalid review decision.')
    q = get_object_or_404(Question.objects.select_for_update(), pk=question_id)
    if decision in {'submit', 'publish'}:
        from .serializers import validate_sources
        if q.topic_id not in visible_topic_ids():
            raise ValidationError('Question topic or its subject is inactive.')
        validate_sources(q.sources)
        validate_question({key: getattr(q, key) for key in [
            'text', 'kind', 'difficulty', 'options', 'correct_answer', 'explanation', 'marks']})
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
    subject_ids = {q.get("subject_id") for q in a.questions if q.get("subject_id")}
    if len(subject_ids) > 1:
        raise ValidationError("An assessment cannot span multiple learning domains.")
    consume(user, "assessment", request_id, subject=next(iter(subject_ids), None))
    return Attempt.objects.create(
        owner=user,
        assessment=a,
        request_id=request_id,
        deadline=timezone.now() + timedelta(seconds=a.duration_seconds),
        questions=a.questions,
        negative_marks=a.negative_marks,
    )


@transaction.atomic
def create_assessment(user, data, *, allow_publish=False):
    import hashlib
    import json
    get_user_model().objects.select_for_update().get(pk=user.pk)
    data = data.copy()
    request_id = data.pop('request_id', None)
    fingerprint = hashlib.sha256(json.dumps(data, sort_keys=True, default=str).encode()).hexdigest()
    if data.get('published') and not allow_publish:
        from rest_framework.exceptions import PermissionDenied
        raise PermissionDenied('Only academy administrators can publish assessments.')
    if request_id:
        from .models import QuizGeneration
        old = Assessment.objects.filter(owner=user, request_id=request_id).first()
        if old:
            if old.generated or old.generation_hash != fingerprint:
                raise Conflict('Request key belongs to different assessment settings.')
            return old
        if QuizGeneration.objects.filter(owner=user, request_id=request_id).exists():
            raise Conflict('Request key already used for AI generation.')
    ids = data.pop('question_ids')
    selected = {question.pk: question for question in visible_questions().filter(pk__in=ids)}
    if len(selected) != len(ids) or any(question.kind != 'mcq' for question in selected.values()):
        raise ValidationError('Select only published objective questions.')
    if len({question.topic.subject_id for question in selected.values()}) != 1:
        raise ValidationError('An assessment must belong to one subject.')
    if data['negative_marks'] > min(question.marks for question in selected.values()):
        raise ValidationError('Negative marks cannot exceed the smallest question mark.')
    assessment = Assessment.objects.create(owner=user, request_id=request_id, generation_hash=fingerprint,
        questions=[snapshot(selected[key]) for key in ids], **data)
    from reporting.services import audit
    audit(user, 'assessment.create', assessment)
    return assessment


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
        'percentage': str((score / total * 100).quantize(Decimal('0.01'))) if total else '0.00',
        'subject_performance': subject_performance(details, attempt.negative_marks),
    }
    attempt.save(update_fields=["state", "submitted_at", "result", "updated_at"])
    return attempt


def subject_performance(details, penalty):
    grouped = {}
    for question in details:
        key = question.get('subject_id') or 'unclassified'
        row = grouped.setdefault(key, {'subject_id': question.get('subject_id'), 'correct': 0,
            'incorrect': 0, 'unanswered': 0, 'score': Decimal(0), 'total_marks': Decimal(0)})
        row['total_marks'] += Decimal(question['marks'])
        if question['correct'] is True:
            row['correct'] += 1
            row['score'] += Decimal(question['marks'])
        elif question['correct'] is False:
            row['incorrect'] += 1
            row['score'] -= penalty
        else:
            row['unanswered'] += 1
    return [{**row, 'score': str(row['score']), 'total_marks': str(row['total_marks'])} for row in grouped.values()]


@transaction.atomic
def autosave_batch(user, attempt_id, responses):
    # Each save locks the same attempt; the outer transaction makes the batch atomic.
    saved = []
    for row in responses:
        response = autosave(user, attempt_id, row['question_id'], row['answer'], row['marked_for_review'], row['revision'])
        if response is None:
            return None
        saved.append(response)
    return saved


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
    consume(user, "assessment", request_id, subject=q.topic.subject_id)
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
