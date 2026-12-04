from collections import defaultdict
from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal

from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.generics import get_object_or_404

from ai_tutor.services import Conflict
from coursework.services import fingerprint, lock_user
from reporting.services import audit
from subscriptions.services import consume

from .graph import lock_catalogue
from .models import SkillAssessment, SkillAttempt, SkillEvidence


def percentage(earned, possible):
    return (
        (Decimal(earned) * 100 / Decimal(possible)).quantize(
            Decimal(".01"), rounding=ROUND_HALF_UP
        )
        if possible
        else Decimal(0)
    )


def visible_assessments():
    return SkillAssessment.objects.filter(status="published", revoked=False).exclude(
        questions__skill__is_active=False
    )


@transaction.atomic
def start_attempt(user, assessment_id, request_id, domain_id=None):
    lock_catalogue(user)
    signature = fingerprint({"assessment": assessment_id, "domain": domain_id})
    old = SkillAttempt.objects.filter(owner=user, request_id=request_id).first()
    if old:
        if old.assessment_id != assessment_id or old.payload_hash != signature:
            raise Conflict("Attempt request key was used for another skill assessment.")
        if old.state == "running" and old.deadline <= timezone.now():
            finalize(old, expired=True)
        return old
    assessment = get_object_or_404(visible_assessments(), pk=assessment_id)
    if user.pk in [assessment.author_id, assessment.reviewer_id]:
        raise PermissionDenied(
            "Assessment authors and reviewers cannot earn evidence from their own assessment."
        )
    previous = SkillAttempt.objects.filter(owner=user, assessment=assessment)
    for row in previous.filter(state="running").select_for_update():
        if row.deadline <= timezone.now():
            finalize(row, expired=True)
        else:
            raise Conflict("A skill assessment attempt is already running.")
    if previous.count() >= assessment.max_attempts:
        raise Conflict("Maximum attempts reached for this assessment version.")
    latest = previous.order_by("-submitted_at").first()
    if (
        latest
        and latest.submitted_at
        and latest.submitted_at + timedelta(seconds=assessment.retry_after_seconds)
        > timezone.now()
    ):
        raise Conflict("Wait for the assessment retry interval before starting again.")
    rows = list(assessment.questions.select_related("skill").all())
    if not rows or len(rows) > 100:
        raise ValidationError("Assessment has an invalid question set.")
    questions = [
        {
            "id": str(row.pk),
            "skill_id": str(row.skill_id),
            "dimension": row.skill.dimension,
            "prompt": row.prompt,
            "options": row.options,
            "answer_index": row.answer_index,
            "explanation": row.explanation,
            "weight": row.weight,
        }
        for row in rows
    ]
    if domain_id:
        from knowledge.models import Subject

        get_object_or_404(Subject, pk=domain_id, is_active=True)
    debit = consume(user, "skill_assessment", request_id, subject=domain_id)
    attempt = SkillAttempt.objects.create(
        owner=user,
        assessment=assessment,
        request_id=request_id,
        payload_hash=signature,
        billing_subject_id=debit.subject_id,
        questions=questions,
        deadline=timezone.now() + timedelta(seconds=assessment.duration_seconds),
    )
    audit(user, "skill_attempt.start", attempt)
    return attempt


def merge_answers(attempt, answers):
    questions = {row["id"]: row for row in attempt.questions}
    seen, merged = set(), dict(attempt.answers)
    for row in answers:
        key, answer = str(row["question_id"]), row["answer"]
        if key in seen or key not in questions:
            raise ValidationError("Repeated or unknown assessment question ID.")
        if answer is not None and not 0 <= answer < len(questions[key]["options"]):
            raise ValidationError("Answer must reference an option in the question.")
        seen.add(key)
        merged[key] = answer
    return merged


def finalize(attempt, expired=False):
    if attempt.state == "submitted":
        return attempt
    groups = defaultdict(
        lambda: {"earned": 0, "possible": 0, "items": 0, "dimension": ""}
    )
    details, earned, possible = [], 0, 0
    for question in attempt.questions:
        answer = attempt.answers.get(question["id"])
        correct = answer == question["answer_index"] if answer is not None else None
        weight = question["weight"]
        group = groups[question["skill_id"]]
        group["possible"] += weight
        group["items"] += 1
        group["dimension"] = question["dimension"]
        possible += weight
        if correct:
            earned += weight
            group["earned"] += weight
        details.append({**question, "answer": answer, "correct": correct})
    now = timezone.now()
    attempt.state, attempt.submitted_at = "submitted", min(now, attempt.deadline)
    # Expiry is measured at the server deadline, not delayed worker/GET execution time.
    earned_at = min(now, attempt.deadline)
    skill_scores = []
    for skill, row in groups.items():
        score = percentage(row["earned"], row["possible"])
        evidence, _ = SkillEvidence.objects.get_or_create(
            owner=attempt.owner,
            attempt=attempt,
            skill_id=skill,
            defaults={
                "dimension": row["dimension"],
                "score_percent": score,
                "question_count": row["items"],
                "earned_at": earned_at,
            },
        )
        skill_scores.append(
            {
                "skill_id": skill,
                "dimension": row["dimension"],
                "score_percent": float(score),
                "question_count": row["items"],
                "evidence_id": str(evidence.pk),
            }
        )
    attempt.result = {
        "method": "weighted_objective_skill_assessment_v1",
        "score_percent": float(percentage(earned, possible)),
        "earned_weight": earned,
        "possible_weight": possible,
        "skills": skill_scores,
        "questions": details,
        "expired": expired,
        "late_answers_ignored": expired,
        "assurance": "objective_auto_scored_unproctored",
        "limitations": [
            "This assessment is not proctored or a verified skill certificate.",
            "Chat activity, course completion and self-ratings are not used as proficiency evidence.",
        ],
    }
    attempt.save(
        update_fields=[
            "state",
            "submitted_at",
            "answers",
            "result",
            "submit_hash",
            "revision",
            "updated_at",
        ]
    )
    audit(attempt.owner, "skill_attempt.submit", attempt, {"expired": expired})
    return attempt


@transaction.atomic
def update_attempt(user, pk, data, submit=False):
    lock_user(user)
    attempt = get_object_or_404(
        SkillAttempt.objects.select_for_update(), owner=user, pk=pk
    )
    signature = fingerprint(data)
    if attempt.state == "submitted":
        if submit and (
            attempt.submit_hash == signature or attempt.result.get("expired")
        ):
            return attempt
        raise Conflict("Attempt already submitted; its answers are immutable.")
    if attempt.deadline <= timezone.now():
        return finalize(attempt, expired=True)
    if attempt.revision != data["revision"]:
        raise Conflict("Attempt changed; reload the current revision.")
    attempt.answers = merge_answers(attempt, data["answers"])
    attempt.revision += 1
    if submit:
        attempt.submit_hash = signature
        return finalize(attempt)
    attempt.save(update_fields=["answers", "revision", "updated_at"])
    return attempt


@transaction.atomic
def expire_attempt(user, pk):
    lock_user(user)
    row = get_object_or_404(SkillAttempt.objects.select_for_update(), owner=user, pk=pk)
    if row.state == "running" and row.deadline <= timezone.now():
        finalize(row, expired=True)
    return row
