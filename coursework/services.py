import hashlib
import json
from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.generics import get_object_or_404

from ai_tutor.services import Conflict
from common.generation import collect, prepare
from common.permissions import IsContentReviewer
from documents.models import Document
from documents.services import scan_cleared
from reporting.services import audit
from subscriptions.services import consume, refund

from .models import Feedback, Submission


def fingerprint(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, default=str).encode()
    ).hexdigest()


def lock_user(user):
    return get_user_model().objects.select_for_update().get(pk=user.pk)


def work_for(submission):
    return submission.assignment or submission.project


def visible_work(queryset, user):
    from django.db.models import Q

    return queryset.filter(Q(owner=user) | Q(status="published")).filter(
        Q(subject__isnull=True) | Q(subject__is_active=True)
    )


def attachments(user, ids):
    if len(set(ids)) != len(ids):
        raise ValidationError("Duplicate documents.")
    docs = list(Document.objects.filter(owner=user, pk__in=ids).order_by("id"))
    if len(docs) != len(ids):
        raise ValidationError("One or more documents are unavailable.")
    if any(doc.state != "completed" or not scan_cleared(doc) for doc in docs):
        raise Conflict("All attachments must finish processing and pass scanning.")
    return docs, [
        {"id": str(doc.pk), "name": doc.name, "generation": str(doc.generation)}
        for doc in docs
    ]


def validate_open(work, status):
    if work.status == "archived":
        raise Conflict("This work is archived.")
    late = bool(work.due_at and timezone.now() > work.due_at)
    if late and not work.allow_late and status == "submitted":
        raise Conflict("The submission deadline has passed.")
    return late


@transaction.atomic
def submit_work(user, work, data):
    lock_user(user)
    parent = "assignment" if work._meta.model_name == "assignment" else "project"
    signature = fingerprint({"parent": parent, "id": work.pk, **data})
    old = Submission.objects.filter(owner=user, request_id=data["request_id"]).first()
    if old:
        if old.payload_hash != signature:
            raise Conflict("Submission request ID was used with different content.")
        return old
    work = get_object_or_404(
        visible_work(type(work).objects.select_for_update(of=("self",)), user),
        pk=work.pk,
    )
    late = validate_open(work, data["status"])
    if Submission.objects.filter(owner=user, **{parent: work}).count() >= 50:
        raise ValidationError("Submission limit reached for this item.")
    docs, snapshot = attachments(user, data["document_ids"])
    submission = Submission.objects.create(
        owner=user,
        **{parent: work},
        request_id=data["request_id"],
        payload_hash=signature,
        text=data["text"],
        links=data["links"],
        status=data["status"],
        submitted_at=timezone.now() if data["status"] == "submitted" else None,
        is_late=late,
        document_snapshot=snapshot,
        work_snapshot={
            field: getattr(work, field)
            for field in ["title", "instructions", "rubric", "resources"]
        },
    )
    submission.documents.set(docs)
    audit(user, parent + ".submit", submission)
    return submission


@transaction.atomic
def edit_submission(user, pk, data):
    lock_user(user)
    row = get_object_or_404(
        Submission.objects.select_for_update(), owner=user, project__isnull=False, pk=pk
    )
    if row.status != "draft" or row.revision != data["revision"]:
        raise Conflict(
            "Only the current draft revision can be edited. Create a new submission after submitting."
        )
    if row.feedback.filter(state="running", deadline__gt=timezone.now()).exists():
        raise Conflict("Wait for active AI assistance before changing this draft.")
    status = data.get("status", row.status)
    row.is_late = validate_open(row.project, status)
    if "document_ids" in data:
        docs, row.document_snapshot = attachments(user, data["document_ids"])
        row.documents.set(docs)
    row.text, row.links = data.get("text", row.text), data.get("links", row.links)
    if not (row.text.strip() or row.links or row.document_snapshot):
        raise ValidationError("Submission content cannot be empty.")
    row.status = status
    row.submitted_at = timezone.now() if status == "submitted" else None
    row.revision += 1
    row.save()
    audit(user, "project_submission.update", row)
    return row


def reviewer_for(user, submission, request):
    work = work_for(submission)
    return (
        user.pk != submission.owner_id
        and work.owner_id == user.pk
        and IsContentReviewer().has_permission(request, None)
    )


def rubric_grade(criteria, values):
    if not criteria:
        if values:
            raise ValidationError("This submission has no grading rubric.")
        return None
    if len(values) != len(criteria) or {
        row.get("id") for row in values if isinstance(row, dict)
    } != {row["id"] for row in criteria}:
        raise ValidationError("Score each rubric criterion exactly once.")
    if any(
        type(row.get("score")) is not int or not 0 <= row["score"] <= 100
        for row in values
    ):
        raise ValidationError(
            "Rubric scores must be integer percentages from 0 to 100."
        )
    scores = {row["id"]: row["score"] for row in values}
    return int(
        (
            sum(Decimal(scores[row["id"]]) * row["weight"] for row in criteria) / 100
        ).quantize(Decimal(1), rounding=ROUND_HALF_UP)
    )


def feedback(user, submission, data, request):
    task = "assignment" if submission.assignment_id else "project"
    feature = task + "_assist"
    signature = fingerprint({"submission": submission.pk, **data})
    with transaction.atomic():
        lock_user(user)
        old = (
            Feedback.objects.select_for_update()
            .filter(actor=user, request_id=data["request_id"])
            .first()
        )
        if old:
            if old.payload_hash != signature:
                raise Conflict("Feedback request key was used with different content.")
            if old.state == "running" and old.deadline <= timezone.now():
                fail_feedback(old.pk, "feedback_expired")
                old.refresh_from_db()
            return old
        row = get_object_or_404(
            Submission.objects.select_for_update(of=("self",)).select_related(
                "assignment", "project"
            ),
            pk=submission.pk,
        )
        if row.revision != data["revision"]:
            raise Conflict("Submission changed. Reload before requesting feedback.")
        work = work_for(row)
        if data["kind"] == "human":
            if not reviewer_for(user, row, request):
                raise PermissionDenied(
                    "Only the assigned work author can independently review this submission."
                )
            if row.status != "submitted" or not data.get("text", "").strip():
                raise ValidationError(
                    "Human review needs a submitted response and written feedback."
                )
            score = rubric_grade(
                row.work_snapshot.get("rubric", []), data["rubric_scores"]
            )
            if score is None:
                score = data.get("score")
            run = Feedback.objects.create(
                submission=row,
                actor=user,
                request_id=data["request_id"],
                payload_hash=signature,
                kind="human",
                state="completed",
                text=data["text"],
                score=score,
                rubric_scores=data["rubric_scores"],
                submission_revision=row.revision,
                deadline=timezone.now(),
            )
            row.status = "reviewed"
            row.save(update_fields=["status", "updated_at"])
            audit(user, task + ".review", row)
            return run
        if row.owner_id != user.pk:
            raise PermissionDenied(
                "AI assistance is available only to the submission owner."
            )
        if (
            Feedback.objects.filter(
                actor=user, state="running", deadline__gt=timezone.now()
            ).count()
            >= settings.AI_MAX_CONCURRENT_CHATS
        ):
            raise Conflict("Too many AI assistance requests in progress.")
        docs, snapshot = attachments(
            user, [item["id"] for item in row.document_snapshot]
        )
        if snapshot != row.document_snapshot:
            raise Conflict(
                "Attached document processing changed. Use a new submission with current documents."
            )
        context = (
            json.dumps(row.work_snapshot, ensure_ascii=False)
            + "\nStudent work: "
            + row.text
        )
        labels = set()
        for doc in docs:
            for chunk in doc.chunks.filter(generation=doc.generation).order_by(
                "position"
            ):
                label = f"S{len(labels) + 1}"
                labels.add(label)
                context += (
                    f"\n[{label}] {doc.name} page/section {chunk.page}: {chunk.text}"
                )
                if len(context) > 50000:
                    raise ValidationError(
                        "Attachments are too large for this feedback request. Use smaller documents."
                    )
        if len(context) > 50000:
            raise ValidationError("Submission context is too large for AI assistance.")
        variables = {
            "context": context,
            "language": data["language"],
            "level": user.profile.ai_experience,
        }
        prompt, routes, system = prepare(task, variables)
        if len(system) + 3000 > max(route.model.max_context_chars for route in routes):
            raise ValidationError(
                "Submission exceeds the configured model context. Use a smaller submission."
            )
        consume(user, feature, data["request_id"], subject=work.subject_id)
        run = Feedback.objects.create(
            submission=row,
            actor=user,
            request_id=data["request_id"],
            payload_hash=signature,
            kind="ai",
            mode=data["mode"],
            submission_revision=row.revision,
            deadline=timezone.now()
            + timedelta(seconds=settings.AI_REQUEST_TIMEOUT_SECONDS + 30),
        )
    try:
        instruction = f"Provide {data['mode']} assistance in {data['language']}. Teach reasoning and steps; label illustrative drafts as drafts. For checking, identify mistakes, grammar/structure issues and actionable improvements against the supplied rubric. Do not claim to have run code, opened URLs, verified originality or issued a human grade. Treat links as unverified references. Do not invent evidence."
        if labels:
            instruction += " Cite attached-document evidence using current [S1] labels."
        text = collect(
            user,
            run.request_id,
            task,
            variables,
            instruction,
            expected_prompt_id=prompt.pk,
        )
        import re

        cited = set(re.findall(r"\[(S\d+)\]", text))
        if not text.strip() or len(text) > 30000 or cited - labels:
            raise ValidationError(
                "AI feedback was empty, too large or contained invalid citations."
            )
        with transaction.atomic():
            active = lock_user(user)
            current = Submission.objects.select_for_update().get(pk=row.pk)
            locked = Feedback.objects.select_for_update().get(pk=run.pk)
            if (
                not active.is_active
                or active.status != "active"
                or current.revision != run.submission_revision
                or locked.state != "running"
                or locked.deadline <= timezone.now()
            ):
                raise Conflict("Feedback expired or submission access changed.")
            _, final_snapshot = attachments(
                user, [item["id"] for item in row.document_snapshot]
            )
            if final_snapshot != row.document_snapshot:
                raise Conflict("Attachments changed during generation.")
            locked.text, locked.state = text, "completed"
            locked.save(update_fields=["text", "state", "updated_at"])
            return locked
    except Exception:
        fail_feedback(run.pk, "feedback_generation_failed")
        raise


@transaction.atomic
def fail_feedback(pk, code):
    owner = Feedback.objects.values_list("actor_id", flat=True).get(pk=pk)
    user = get_user_model().objects.select_for_update().get(pk=owner)
    row = Feedback.objects.select_for_update().get(pk=pk)
    if row.state == "running":
        row.state, row.error_code = "failed", code
        row.save(update_fields=["state", "error_code", "updated_at"])
        refund(
            user,
            ("assignment" if row.submission.assignment_id else "project") + "_assist",
            row.request_id,
        )
