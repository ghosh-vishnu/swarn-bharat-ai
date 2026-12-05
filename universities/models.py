from django.conf import settings
from django.db import models

from common.models import TimestampedModel


class Institution(TimestampedModel):
    name = models.CharField(max_length=200)
    code = models.SlugField(max_length=40, unique=True)
    website = models.URLField(blank=True)
    description = models.TextField(blank=True)
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, on_delete=models.PROTECT, related_name="+"
    )
    status = models.CharField(
        max_length=12,
        choices=[
            ("pending", "Pending"),
            ("active", "Active"),
            ("inactive", "Inactive"),
        ],
        default="pending",
    )

    class Meta:
        ordering = ["name", "id"]


class Department(TimestampedModel):
    institution = models.ForeignKey(
        Institution, on_delete=models.PROTECT, related_name="departments"
    )
    name = models.CharField(max_length=200)
    code = models.SlugField(max_length=40)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["name", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["institution", "code"],
                name="unique_institution_department_code",
            )
        ]


class Program(TimestampedModel):
    institution = models.ForeignKey(
        Institution, on_delete=models.PROTECT, related_name="programs"
    )
    department = models.ForeignKey(
        Department, on_delete=models.PROTECT, related_name="programs"
    )
    name = models.CharField(max_length=200)
    code = models.SlugField(max_length=40)
    subjects = models.ManyToManyField("knowledge.Subject", blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["name", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["institution", "code"], name="unique_institution_program_code"
            )
        ]


class Term(TimestampedModel):
    institution = models.ForeignKey(
        Institution, on_delete=models.PROTECT, related_name="terms"
    )
    name = models.CharField(max_length=200)
    academic_year = models.CharField(max_length=20)
    starts_on = models.DateField()
    ends_on = models.DateField()
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["-starts_on", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["institution", "name", "academic_year"],
                name="unique_institution_term",
            ),
            models.CheckConstraint(
                condition=models.Q(ends_on__gte=models.F("starts_on")),
                name="institution_term_valid_dates",
            ),
        ]


class Cohort(TimestampedModel):
    institution = models.ForeignKey(
        Institution, on_delete=models.PROTECT, related_name="cohorts"
    )
    program = models.ForeignKey(
        Program, on_delete=models.PROTECT, related_name="cohorts"
    )
    term = models.ForeignKey(Term, on_delete=models.PROTECT, related_name="cohorts")
    name = models.CharField(max_length=200)
    code = models.SlugField(max_length=40)
    is_active = models.BooleanField(default=True)
    target_role = models.ForeignKey(
        "careers.CareerRole", null=True, blank=True, on_delete=models.PROTECT
    )
    readiness_policy = models.ForeignKey(
        "skills.ReadinessPolicy", null=True, blank=True, on_delete=models.PROTECT
    )

    class Meta:
        ordering = ["name", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["institution", "code"], name="unique_institution_cohort_code"
            )
        ]


class InstitutionMembership(TimestampedModel):
    institution = models.ForeignKey(
        Institution, on_delete=models.PROTECT, related_name="memberships"
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="institution_memberships",
    )
    role = models.CharField(
        max_length=20,
        choices=[
            ("institution_admin", "Institution administrator"),
            ("faculty", "Faculty"),
            ("mentor", "Mentor"),
            ("student", "Student"),
        ],
    )
    status = models.CharField(
        max_length=12,
        choices=[("invited", "Invited"), ("active", "Active"), ("revoked", "Revoked")],
        default="invited",
    )
    invited_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    accepted_at = models.DateTimeField(null=True, blank=True)
    share_learning_data = models.BooleanField(default=False)
    share_readiness_data = models.BooleanField(default=False)

    class Meta:
        ordering = ["-created_at", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["institution", "user"],
                name="unique_institution_user_membership",
            )
        ]


class CohortMembership(TimestampedModel):
    cohort = models.ForeignKey(
        Cohort, on_delete=models.PROTECT, related_name="enrollments"
    )
    membership = models.ForeignKey(
        InstitutionMembership,
        on_delete=models.PROTECT,
        related_name="cohort_enrollments",
    )
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["created_at", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["cohort", "membership"], name="unique_cohort_membership"
            )
        ]


class FacultyFeedback(TimestampedModel):
    cohort = models.ForeignKey(Cohort, on_delete=models.PROTECT)
    student = models.ForeignKey(InstitutionMembership, on_delete=models.PROTECT)
    author = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    request_id = models.UUIDField()
    payload_hash = models.CharField(max_length=64)
    text = models.TextField()
    kind = models.CharField(
        max_length=12,
        choices=[("academic", "Academic"), ("mentoring", "Mentoring")],
        default="academic",
    )

    class Meta:
        ordering = ["-created_at", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["author", "request_id"], name="unique_faculty_feedback_request"
            )
        ]


class Curriculum(TimestampedModel):
    program = models.ForeignKey(
        Program, on_delete=models.PROTECT, related_name="curricula"
    )
    term = models.ForeignKey(Term, on_delete=models.PROTECT)
    author = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    title = models.CharField(max_length=200)
    version = models.PositiveIntegerField()
    revision = models.PositiveIntegerField(default=1)
    status = models.CharField(
        max_length=12,
        choices=[(s, s) for s in ["draft", "review", "approved", "rejected"]],
        default="draft",
    )

    class Meta:
        ordering = ["-created_at", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["program", "term", "version"], name="unique_curriculum_version"
            )
        ]


class CurriculumSkillMapping(TimestampedModel):
    curriculum = models.ForeignKey(
        Curriculum, on_delete=models.CASCADE, related_name="skill_mappings"
    )
    skill = models.ForeignKey("careers.IndustrySkill", on_delete=models.PROTECT)
    subject = models.ForeignKey(
        "knowledge.Subject", null=True, on_delete=models.PROTECT
    )
    topic = models.ForeignKey("knowledge.Topic", null=True, on_delete=models.PROTECT)
    course = models.ForeignKey(
        "student_tools.Course", null=True, on_delete=models.PROTECT
    )
    level = models.CharField(
        max_length=16,
        choices=[(s, s) for s in ["beginner", "intermediate", "advanced"]],
    )
    rationale = models.TextField()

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
                name="curriculum_mapping_one_resource",
            )
        ]


class CurriculumReview(TimestampedModel):
    curriculum = models.ForeignKey(
        Curriculum, on_delete=models.PROTECT, related_name="reviews"
    )
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    request_id = models.UUIDField()
    payload_hash = models.CharField(max_length=64)
    revision = models.PositiveIntegerField()
    decision = models.CharField(
        max_length=12, choices=[(s, s) for s in ["submit", "approve", "reject"]]
    )
    reason = models.TextField()
    snapshot = models.JSONField()

    class Meta:
        ordering = ["created_at", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["actor", "request_id"], name="unique_curriculum_review_request"
            )
        ]


class Intervention(TimestampedModel):
    cohort = models.ForeignKey(Cohort, on_delete=models.PROTECT)
    student = models.ForeignKey(
        InstitutionMembership, on_delete=models.PROTECT, related_name="interventions"
    )
    author = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    mentor = models.ForeignKey(
        InstitutionMembership,
        null=True,
        on_delete=models.PROTECT,
        related_name="mentored_interventions",
    )
    request_id = models.UUIDField()
    payload_hash = models.CharField(max_length=64)
    title = models.CharField(max_length=200)
    concern = models.TextField()
    action_plan = models.TextField()
    follow_up_on = models.DateField()
    status = models.CharField(
        max_length=16,
        choices=[(s, s) for s in ["open", "in_progress", "resolved", "cancelled"]],
        default="open",
    )
    outcome = models.TextField(blank=True)
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        ordering = ["follow_up_on", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["author", "request_id"], name="unique_intervention_request"
            )
        ]


class InterventionEvent(TimestampedModel):
    intervention = models.ForeignKey(
        Intervention, on_delete=models.PROTECT, related_name="events"
    )
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    request_id = models.UUIDField()
    payload_hash = models.CharField(max_length=64)
    kind = models.CharField(
        max_length=12, choices=[(s, s) for s in ["update", "follow_up", "mentor"]]
    )
    details = models.JSONField()

    class Meta:
        ordering = ["created_at", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["actor", "request_id"], name="unique_intervention_event_request"
            )
        ]


class InstitutionReport(TimestampedModel):
    institution = models.ForeignKey(Institution, on_delete=models.PROTECT)
    department = models.ForeignKey(Department, null=True, on_delete=models.PROTECT)
    generated_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    scope_hash = models.CharField(max_length=64)
    snapshot = models.JSONField()

    class Meta:
        ordering = ["-created_at", "id"]
