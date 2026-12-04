from django.conf import settings
from django.db import models

from common.models import TimestampedModel


class LearningPath(TimestampedModel):
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    request_id = models.UUIDField()
    payload_hash = models.CharField(max_length=64)
    source_report = models.ForeignKey("skills.SkillGapReport", on_delete=models.PROTECT)
    snapshot = models.JSONField()
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        ordering = ["-created_at", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["owner", "request_id"], name="unique_learning_path_request"
            )
        ]


class LearningPathStep(TimestampedModel):
    path = models.ForeignKey(
        LearningPath, on_delete=models.CASCADE, related_name="steps"
    )
    skill = models.ForeignKey("careers.IndustrySkill", on_delete=models.PROTECT)
    title = models.CharField(max_length=200)
    position = models.PositiveSmallIntegerField()
    required_level = models.CharField(max_length=16)
    required_score_percent = models.PositiveSmallIntegerField()
    prerequisites = models.JSONField(default=list)
    resources = models.JSONField(default=list)
    status = models.CharField(
        max_length=12,
        choices=[
            ("planned", "Planned"),
            ("in_progress", "In progress"),
            ("completed", "Completed"),
        ],
        default="planned",
    )
    evidence = models.ForeignKey(
        "skills.SkillEvidence", null=True, blank=True, on_delete=models.PROTECT
    )

    class Meta:
        ordering = ["position", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["path", "skill"], name="unique_learning_path_skill"
            )
        ]


class PathProgressEvent(TimestampedModel):
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    path = models.ForeignKey(LearningPath, on_delete=models.PROTECT)
    request_id = models.UUIDField()
    payload_hash = models.CharField(max_length=64)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["owner", "request_id"], name="unique_path_progress_request"
            )
        ]


class SkillPassport(TimestampedModel):
    owner = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    headline = models.CharField(max_length=200, blank=True)
    bio = models.TextField(blank=True)

    class Meta:
        ordering = ["-created_at", "id"]


class PassportEvidence(TimestampedModel):
    passport = models.ForeignKey(
        SkillPassport, on_delete=models.PROTECT, related_name="evidence"
    )
    request_id = models.UUIDField()
    payload_hash = models.CharField(max_length=64)
    skill = models.ForeignKey(
        "careers.IndustrySkill", null=True, blank=True, on_delete=models.PROTECT
    )
    kind = models.CharField(
        max_length=16,
        choices=[
            ("skill_assessment", "Skill assessment"),
            ("course", "Course completion"),
            ("project", "Project submission"),
            ("certificate", "Certificate"),
        ],
    )
    skill_evidence = models.ForeignKey(
        "skills.SkillEvidence", null=True, blank=True, on_delete=models.PROTECT
    )
    enrollment = models.ForeignKey(
        "student_tools.CourseEnrollment",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
    )
    submission = models.ForeignKey(
        "coursework.Submission", null=True, blank=True, on_delete=models.PROTECT
    )
    document = models.ForeignKey(
        "documents.Document", null=True, blank=True, on_delete=models.PROTECT
    )
    title = models.CharField(max_length=200)
    source_snapshot = models.JSONField()
    verification_institution = models.ForeignKey(
        "universities.Institution", on_delete=models.PROTECT
    )
    status = models.CharField(
        max_length=12,
        choices=[
            ("submitted", "Submitted"),
            ("verified", "Verified"),
            ("rejected", "Rejected"),
            ("revoked", "Revoked"),
            ("withdrawn", "Withdrawn"),
        ],
        default="submitted",
    )
    verifier = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
    )
    verified_at = models.DateTimeField(null=True, blank=True)
    valid_until = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["passport", "request_id"],
                name="unique_passport_evidence_request",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(
                        kind="skill_assessment",
                        skill_evidence__isnull=False,
                        enrollment__isnull=True,
                        submission__isnull=True,
                        document__isnull=True,
                    )
                    | models.Q(
                        kind="course",
                        skill_evidence__isnull=True,
                        enrollment__isnull=False,
                        submission__isnull=True,
                        document__isnull=True,
                    )
                    | models.Q(
                        kind="project",
                        skill_evidence__isnull=True,
                        enrollment__isnull=True,
                        submission__isnull=False,
                        document__isnull=True,
                    )
                    | models.Q(
                        kind="certificate",
                        skill_evidence__isnull=True,
                        enrollment__isnull=True,
                        submission__isnull=True,
                        document__isnull=False,
                    )
                ),
                name="passport_evidence_one_source",
            ),
            models.CheckConstraint(
                condition=~models.Q(status="verified")
                | models.Q(
                    verifier__isnull=False,
                    verified_at__isnull=False,
                    valid_until__isnull=False,
                ),
                name="passport_verified_metadata",
            ),
        ]


class EvidenceVerification(TimestampedModel):
    evidence = models.ForeignKey(
        PassportEvidence, on_delete=models.PROTECT, related_name="verifications"
    )
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    request_id = models.UUIDField()
    payload_hash = models.CharField(max_length=64)
    decision = models.CharField(
        max_length=12,
        choices=[
            ("verified", "Verified"),
            ("rejected", "Rejected"),
            ("revoked", "Revoked"),
        ],
    )
    reason = models.TextField()
    cohort = models.ForeignKey("universities.Cohort", on_delete=models.PROTECT)

    class Meta:
        ordering = ["created_at", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["actor", "request_id"],
                name="unique_evidence_verification_request",
            )
        ]


class PassportShareLink(TimestampedModel):
    passport = models.ForeignKey(
        SkillPassport, on_delete=models.PROTECT, related_name="share_links"
    )
    request_id = models.UUIDField()
    payload_hash = models.CharField(max_length=64)
    token_hash = models.CharField(max_length=64, unique=True)
    evidence = models.ManyToManyField(PassportEvidence)
    include_profile = models.BooleanField(default=False)
    expires_at = models.DateTimeField()
    revoked_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["passport", "request_id"], name="unique_passport_share_request"
            )
        ]
