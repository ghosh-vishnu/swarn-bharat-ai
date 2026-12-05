import hashlib
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.db.models import Exists, OuterRef, Q
from django.utils import timezone
from django.utils.crypto import salted_hmac
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.generics import get_object_or_404

from ai_tutor.services import Conflict
from coursework.services import fingerprint
from documents.services import scan_cleared
from reporting.services import audit
from skills.graph import lock_catalogue
from skills.models import SkillEvidence
from universities.access import active_memberships, scoped_student, staff_cohorts
from universities.models import CohortMembership

from .models import (
    EvidenceVerification,
    PassportEvidence,
    PassportShareLink,
    SkillPassport,
)


def evidence_scope(user):
    eligible = CohortMembership.objects.filter(
        cohort__in=staff_cohorts(user),
        is_active=True,
        membership__status="active",
        membership__role="student",
        membership__institution_id=OuterRef("verification_institution_id"),
        membership__user_id=OuterRef("passport__owner_id"),
        membership__user__is_active=True,
        membership__user__status="active",
    )
    return (
        PassportEvidence.objects.annotate(_assigned=Exists(eligible))
        .filter(Q(passport__owner=user) | Q(_assigned=True))
        .exclude(~Q(passport__owner=user), status="withdrawn")
    )


def source_data(row):
    owner = row.passport.owner
    if row.kind == "skill_assessment":
        source = row.skill_evidence
        if (
            source.owner_id != owner.pk
            or source.attempt.state != "submitted"
            or source.attempt.assessment.revoked
            or not source.skill.is_active
        ):
            raise ValidationError(
                "Skill-assessment evidence is unavailable or revoked."
            )
        return {
            "source_id": str(source.pk),
            "attempt_id": str(source.attempt_id),
            "skill_id": str(source.skill_id),
            "score_percent": str(source.score_percent),
            "question_count": source.question_count,
            "earned_at": source.earned_at.isoformat(),
            "assurance": "objective_auto_scored_unproctored",
        }
    if row.kind == "course":
        source = row.enrollment
        from student_tools.course_services import available_lessons, completion

        total, completed = completion(source)
        if (
            source.owner_id != owner.pk
            or not total
            or total != completed
            or source.course.status != "published"
            or not source.course.subject.is_active
        ):
            raise ValidationError(
                "Course completion evidence is not currently satisfied."
            )
        curriculum = list(
            available_lessons(source.course)
            .order_by("id")
            .values_list("id", "content_version_id")
        )
        return {
            "source_id": str(source.pk),
            "course_id": str(source.course_id),
            "course_title": source.course.title,
            "completed_lessons": completed,
            "curriculum_hash": fingerprint(curriculum),
            "assurance": "platform_course_completion_not_skill_certification",
        }
    if row.kind == "project":
        source = row.submission
        review = (
            source.feedback.filter(
                kind="human", state="completed", submission_revision=source.revision
            )
            .exclude(actor=owner)
            .order_by("-created_at", "-id")
            .first()
        )
        if (
            source.owner_id != owner.pk
            or not source.project_id
            or source.status != "reviewed"
            or not review
        ):
            raise ValidationError(
                "A reviewed project submission with independent human feedback is required."
            )
        documents = {str(doc.pk): doc for doc in source.documents.all()}
        snapshots = {
            item["id"]: item["generation"] for item in source.document_snapshot
        }
        if set(documents) != set(snapshots) or any(
            str(doc.generation) != snapshots[key]
            or doc.state != "completed"
            or not scan_cleared(doc)
            for key, doc in documents.items()
        ):
            raise ValidationError(
                "Reviewed project attachments changed or are unavailable."
            )
        return {
            "source_id": str(source.pk),
            "project_id": str(source.project_id),
            "revision": source.revision,
            "review_id": str(review.pk),
            "review_score": review.score,
            "artifact_hash": fingerprint(
                {
                    "text": source.text,
                    "links": source.links,
                    "documents": source.document_snapshot,
                }
            ),
            "assurance": "human_reviewed_project_artifact",
        }
    source = row.document
    if (
        source is None
        or source.owner_id != owner.pk
        or source.state != "completed"
        or not scan_cleared(source)
    ):
        raise ValidationError(
            "Certificate document must be owned, processed and scanned."
        )
    return {
        "source_id": str(source.pk),
        "generation": str(source.generation),
        "sha256": source.sha256,
        "assurance": "uploaded_certificate_requires_issuer_authenticity_review",
    }


def source_valid(row):
    try:
        return source_data(row) == row.source_snapshot
    except ValidationError:
        return False


def public_valid(row):
    return (
        row.status == "verified"
        and row.valid_until
        and row.valid_until > timezone.now()
        and row.verification_institution.status == "active"
        and row.passport.owner.is_active
        and row.passport.owner.status == "active"
        and source_valid(row)
    )


@transaction.atomic
def submit_evidence(user, values):
    lock_catalogue(user)
    passport = get_object_or_404(SkillPassport, owner=user, pk=values["passport_id"])
    signature = fingerprint(values)
    old = passport.evidence.filter(request_id=values["request_id"]).first()
    if old:
        if old.payload_hash != signature:
            raise Conflict("Evidence key was used for another claim.")
        return old
    if passport.evidence.count() >= 500:
        raise ValidationError("Maximum 500 evidence records per passport.")
    member = get_object_or_404(
        active_memberships(user),
        institution_id=values["institution_id"],
        role="student",
    )
    models = {}
    from coursework.models import Submission
    from documents.models import Document
    from student_tools.models import CourseEnrollment

    models = {
        "skill_assessment": (SkillEvidence, "skill_evidence"),
        "course": (CourseEnrollment, "enrollment"),
        "project": (Submission, "submission"),
        "certificate": (Document, "document"),
    }
    model, field = models[values["kind"]]
    source = get_object_or_404(model, pk=values["source_id"], owner=user)
    skill = None
    if values.get("skill_id"):
        from careers.models import IndustrySkill

        skill = get_object_or_404(IndustrySkill, pk=values["skill_id"], is_active=True)
    if field == "skill_evidence":
        if skill and skill.pk != source.skill_id:
            raise ValidationError("Claimed skill must match the assessment evidence.")
        skill = source.skill
    row = PassportEvidence(
        passport=passport,
        request_id=values["request_id"],
        payload_hash=signature,
        kind=values["kind"],
        skill=skill,
        title=values["title"],
        verification_institution=member.institution,
        **{field: source},
    )
    row.source_snapshot = source_data(row)
    row.save()
    audit(user, "passport_evidence.submit", row)
    return row


@transaction.atomic
def verify_evidence(user, pk, values):
    lock_catalogue(user)
    row = get_object_or_404(evidence_scope(user), pk=pk)
    if row.passport.owner_id == user.pk:
        raise PermissionDenied("Self-verification is not allowed.")
    member = scoped_student(user, row.passport.owner_id, values["cohort_id"])
    if member.institution_id != row.verification_institution_id:
        raise PermissionDenied("Evidence was submitted to another institution.")
    signature = fingerprint({"evidence": pk, **values})
    old = EvidenceVerification.objects.filter(
        actor=user, request_id=values["request_id"]
    ).first()
    if old:
        if old.payload_hash != signature:
            raise Conflict("Verification key was used for another decision.")
        return row
    decision = values["decision"]
    if (decision in ["verified", "rejected"] and row.status != "submitted") or (
        decision == "revoked" and row.status != "verified"
    ):
        raise Conflict("This decision is not valid for the evidence state.")
    if decision == "verified":
        if not source_valid(row):
            raise ValidationError(
                "Source changed or is unavailable; a new evidence submission is required."
            )
        row.verifier, row.verified_at = user, timezone.now()
        row.valid_until = timezone.now() + timedelta(days=values["valid_for_days"])
    row.status = decision
    row.save(
        update_fields=["status", "verifier", "verified_at", "valid_until", "updated_at"]
    )
    EvidenceVerification.objects.create(
        evidence=row,
        actor=user,
        request_id=values["request_id"],
        payload_hash=signature,
        decision=decision,
        reason=values["reason"],
        cohort_id=values["cohort_id"],
    )
    audit(user, "passport_evidence." + decision, row)
    return row


def share_token(row):
    return (
        str(row.pk)
        + "."
        + salted_hmac(
            "passport_share_v1",
            str(row.pk),
            secret=settings.SECRET_KEY,
            algorithm="sha256",
        ).hexdigest()
    )


@transaction.atomic
def create_share(user, passport_id, values):
    lock_catalogue(user)
    passport = get_object_or_404(SkillPassport, pk=passport_id, owner=user)
    signature = fingerprint(values)
    old = passport.share_links.filter(request_id=values["request_id"]).first()
    if old:
        if (
            old.payload_hash != signature
            or old.revoked_at
            or old.expires_at <= timezone.now()
        ):
            raise Conflict(
                "Share request is different, revoked or expired; use a new key."
            )
        token = share_token(old)
        if hashlib.sha256(token.encode()).hexdigest() != old.token_hash:
            raise Conflict(
                "Share signing key changed. Revoke this link and create another."
            )
        return old, token
    ids = values["evidence_ids"]
    if len(set(ids)) != len(ids):
        raise ValidationError("Repeated evidence IDs are not allowed.")
    evidence = list(
        passport.evidence.filter(pk__in=ids).select_related(
            "passport__owner", "verification_institution"
        )
    )
    if len(evidence) != len(ids) or any(not public_valid(row) for row in evidence):
        raise ValidationError("Select only your currently valid, verified evidence.")
    if (
        passport.share_links.filter(
            revoked_at__isnull=True, expires_at__gt=timezone.now()
        ).count()
        >= 10
    ):
        raise ValidationError("Maximum ten active share links per passport.")
    row = PassportShareLink(
        passport=passport,
        request_id=values["request_id"],
        payload_hash=signature,
        include_profile=values["include_profile"],
        expires_at=timezone.now() + timedelta(days=values["expires_in_days"]),
    )
    token = share_token(row)
    row.token_hash = hashlib.sha256(token.encode()).hexdigest()
    row.save()
    row.evidence.set(evidence)
    audit(user, "passport_share.create", row)
    return row, token
