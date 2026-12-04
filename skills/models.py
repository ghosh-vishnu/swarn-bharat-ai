from django.conf import settings
from django.db import models

from careers.models import IndustrySkill
from common.models import TimestampedModel


class SkillRelationship(TimestampedModel):
    skill = models.ForeignKey(
        IndustrySkill, on_delete=models.PROTECT, related_name="relationships"
    )
    related_skill = models.ForeignKey(
        IndustrySkill, on_delete=models.PROTECT, related_name="incoming_relationships"
    )
    kind = models.CharField(
        max_length=16,
        choices=[
            ("prerequisite", "Prerequisite"),
            ("related", "Related"),
            ("part_of", "Part of"),
        ],
    )

    class Meta:
        ordering = ["kind", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["skill", "related_skill", "kind"],
                name="unique_skill_relationship",
            ),
            models.CheckConstraint(
                condition=~models.Q(skill=models.F("related_skill")),
                name="skill_relationship_not_self",
            ),
        ]


class SkillMapping(TimestampedModel):
    skill = models.ForeignKey(
        IndustrySkill, on_delete=models.PROTECT, related_name="learning_mappings"
    )
    subject = models.ForeignKey(
        "knowledge.Subject", null=True, blank=True, on_delete=models.PROTECT
    )
    topic = models.ForeignKey(
        "knowledge.Topic", null=True, blank=True, on_delete=models.PROTECT
    )
    course = models.ForeignKey(
        "student_tools.Course", null=True, blank=True, on_delete=models.PROTECT
    )
    required_level = models.CharField(
        max_length=16,
        choices=[
            ("beginner", "Beginner"),
            ("intermediate", "Intermediate"),
            ("advanced", "Advanced"),
        ],
        default="beginner",
    )
    importance = models.PositiveSmallIntegerField(default=1)

    class Meta:
        ordering = ["created_at", "id"]
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(
                        subject__isnull=False, topic__isnull=True, course__isnull=True
                    )
                    | models.Q(
                        subject__isnull=True, topic__isnull=False, course__isnull=True
                    )
                    | models.Q(
                        subject__isnull=True, topic__isnull=True, course__isnull=False
                    )
                ),
                name="skill_mapping_one_learning_target",
            ),
            models.CheckConstraint(
                condition=models.Q(importance__gte=1, importance__lte=5),
                name="skill_mapping_importance_range",
            ),
        ] + [
            models.UniqueConstraint(
                fields=["skill", target], name="unique_skill_mapping_" + target
            )
            for target in ["subject", "topic", "course"]
        ]


class SkillAssessment(TimestampedModel):
    author = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    reviewer = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
    )
    title = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    dimension = models.CharField(max_length=20, choices=IndustrySkill.Dimension.choices)
    duration_seconds = models.PositiveIntegerField(default=1800)
    max_attempts = models.PositiveSmallIntegerField(default=3)
    retry_after_seconds = models.PositiveIntegerField(default=3600)
    status = models.CharField(
        max_length=12,
        choices=[
            ("draft", "Draft"),
            ("published", "Published"),
            ("archived", "Archived"),
        ],
        default="draft",
        db_index=True,
    )
    published_at = models.DateTimeField(null=True, blank=True)
    revoked = models.BooleanField(default=False)
    revocation_reason = models.CharField(max_length=1000, blank=True)

    class Meta:
        ordering = ["-created_at", "id"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(
                    duration_seconds__gte=60,
                    duration_seconds__lte=14400,
                    max_attempts__gte=1,
                    max_attempts__lte=10,
                ),
                name="skill_assessment_limits",
            ),
            models.CheckConstraint(
                condition=~models.Q(status="published")
                | (
                    models.Q(reviewer__isnull=False, published_at__isnull=False)
                    & ~models.Q(author=models.F("reviewer"))
                ),
                name="skill_assessment_independent_review",
            ),
        ]


class SkillQuestion(TimestampedModel):
    assessment = models.ForeignKey(
        SkillAssessment, on_delete=models.PROTECT, related_name="questions"
    )
    skill = models.ForeignKey(
        IndustrySkill, on_delete=models.PROTECT, related_name="skill_questions"
    )
    prompt = models.TextField()
    options = models.JSONField()
    answer_index = models.PositiveSmallIntegerField()
    explanation = models.TextField()
    weight = models.PositiveSmallIntegerField(default=1)
    position = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["position", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["assessment", "position"], name="unique_skill_question_position"
            ),
            models.CheckConstraint(
                condition=models.Q(weight__gte=1, weight__lte=100),
                name="skill_question_weight_range",
            ),
        ]


class SkillAttempt(TimestampedModel):
    payload_hash = models.CharField(max_length=64, blank=True)
    billing_subject = models.ForeignKey(
        "knowledge.Subject", null=True, blank=True, on_delete=models.PROTECT
    )
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    assessment = models.ForeignKey(SkillAssessment, on_delete=models.PROTECT)
    request_id = models.UUIDField()
    questions = models.JSONField()
    answers = models.JSONField(default=dict)
    revision = models.PositiveIntegerField(default=1)
    deadline = models.DateTimeField(db_index=True)
    state = models.CharField(
        max_length=12,
        choices=[("running", "Running"), ("submitted", "Submitted")],
        default="running",
    )
    submitted_at = models.DateTimeField(null=True, blank=True)
    submit_hash = models.CharField(max_length=64, blank=True)
    result = models.JSONField(default=dict)

    class Meta:
        ordering = ["-created_at", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["owner", "request_id"], name="unique_skill_attempt_request"
            ),
            models.CheckConstraint(
                condition=models.Q(state="running", submitted_at__isnull=True)
                | models.Q(state="submitted", submitted_at__isnull=False),
                name="skill_attempt_valid_state",
            ),
        ]


class SkillEvidence(TimestampedModel):
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    attempt = models.ForeignKey(
        SkillAttempt, on_delete=models.PROTECT, related_name="evidence"
    )
    skill = models.ForeignKey(IndustrySkill, on_delete=models.PROTECT)
    dimension = models.CharField(max_length=20, choices=IndustrySkill.Dimension.choices)
    score_percent = models.DecimalField(max_digits=5, decimal_places=2)
    question_count = models.PositiveSmallIntegerField()
    earned_at = models.DateTimeField(db_index=True)

    class Meta:
        ordering = ["-earned_at", "-created_at", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["attempt", "skill"], name="unique_attempt_skill_evidence"
            ),
            models.CheckConstraint(
                condition=models.Q(
                    score_percent__gte=0, score_percent__lte=100, question_count__gte=1
                ),
                name="skill_evidence_valid_score",
            ),
        ]


class ReadinessPolicy(TimestampedModel):
    scoring_method = models.CharField(
        max_length=64, default="role_requirement_achievement_v1", editable=False
    )
    name = models.CharField(max_length=200)
    version = models.PositiveIntegerField()
    author = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    approver = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
    )
    status = models.CharField(
        max_length=12,
        choices=[("draft", "Draft"), ("approved", "Approved"), ("retired", "Retired")],
        default="draft",
    )
    dimension_weights = models.JSONField()
    level_thresholds = models.JSONField()
    minimum_items_per_skill = models.PositiveSmallIntegerField(default=5)
    evidence_max_age_days = models.PositiveSmallIntegerField(default=90)
    approved_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["name", "-version", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["name", "version"], name="unique_readiness_policy_version"
            ),
            models.CheckConstraint(
                condition=~models.Q(status__in=["approved", "retired"])
                | (
                    models.Q(approver__isnull=False, approved_at__isnull=False)
                    & ~models.Q(author=models.F("approver"))
                ),
                name="readiness_policy_independent_approval",
            ),
        ]


class ReportRequest(TimestampedModel):
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    request_id = models.UUIDField()
    payload_hash = models.CharField(max_length=64)
    policy = models.ForeignKey(ReadinessPolicy, on_delete=models.PROTECT)
    report = models.JSONField()
    evidence = models.ManyToManyField(SkillEvidence, blank=True)

    class Meta:
        abstract = True
        ordering = ["-created_at", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["owner", "request_id"], name="%(class)s_request_unique"
            )
        ]


class SkillGapReport(ReportRequest):
    role = models.ForeignKey("careers.CareerRole", on_delete=models.PROTECT)


class ReadinessProfile(TimestampedModel):
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    role = models.ForeignKey("careers.CareerRole", on_delete=models.PROTECT)

    class Meta:
        ordering = ["-created_at", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["owner", "role"], name="unique_owner_role_readiness_profile"
            )
        ]


class ReadinessScore(ReportRequest):
    profile = models.ForeignKey(ReadinessProfile, on_delete=models.PROTECT)


class CareerSimulation(ReportRequest):
    role = models.ForeignKey("careers.CareerRole", on_delete=models.PROTECT)
    alternatives = models.JSONField(default=list)
