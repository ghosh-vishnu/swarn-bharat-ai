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
