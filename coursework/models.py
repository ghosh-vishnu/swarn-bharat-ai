from django.conf import settings
from django.db import models

from common.models import TimestampedModel


class LearningWork(TimestampedModel):
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    subject = models.ForeignKey(
        "knowledge.Subject", null=True, blank=True, on_delete=models.PROTECT
    )
    topic = models.ForeignKey(
        "knowledge.Topic", null=True, blank=True, on_delete=models.PROTECT
    )
    title = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    instructions = models.TextField()
    category = models.CharField(max_length=100, blank=True, db_index=True)
    difficulty = models.CharField(
        max_length=16,
        choices=[(x, x) for x in ["beginner", "intermediate", "advanced"]],
        default="beginner",
    )
    due_at = models.DateTimeField(null=True, blank=True)
    allow_late = models.BooleanField(default=False)
    status = models.CharField(
        max_length=12,
        choices=[(x, x) for x in ["draft", "published", "archived"]],
        default="draft",
        db_index=True,
    )
    rubric = models.JSONField(default=list, blank=True)
    resources = models.JSONField(default=list, blank=True)

    class Meta:
        abstract = True
        ordering = ["-created_at", "-id"]


class Assignment(LearningWork):
    pass


class Project(LearningWork):
    outcomes = models.JSONField(default=list, blank=True)
    ai_generated = models.BooleanField(default=False)


class ProjectGeneration(TimestampedModel):
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    request_id = models.UUIDField()
    payload_hash = models.CharField(max_length=64)
    state = models.CharField(max_length=12, default="running")
    project = models.ForeignKey(Project, null=True, on_delete=models.PROTECT)
    deadline = models.DateTimeField()
    error_code = models.CharField(max_length=80, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["owner", "request_id"], name="project_generation_request"
            )
        ]


class Submission(TimestampedModel):
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    assignment = models.ForeignKey(
        Assignment,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="submissions",
    )
    project = models.ForeignKey(
        Project,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="submissions",
    )
    request_id = models.UUIDField()
    payload_hash = models.CharField(max_length=64)
    text = models.TextField(blank=True)
    links = models.JSONField(default=list, blank=True)
    documents = models.ManyToManyField(
        "documents.Document", blank=True, related_name="coursework_submissions"
    )
    document_snapshot = models.JSONField(default=list)
    work_snapshot = models.JSONField(default=dict)
    status = models.CharField(
        max_length=12,
        choices=[(x, x) for x in ["draft", "submitted", "reviewed"]],
        default="submitted",
    )
    revision = models.PositiveIntegerField(default=1)
    submitted_at = models.DateTimeField(null=True)
    is_late = models.BooleanField(default=False)

    class Meta:
        ordering = ["-created_at", "-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["owner", "request_id"], name="coursework_submission_request"
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(assignment__isnull=False, project__isnull=True)
                    | models.Q(assignment__isnull=True, project__isnull=False)
                ),
                name="coursework_single_parent",
            ),
            models.CheckConstraint(
                condition=models.Q(status="draft", submitted_at__isnull=True)
                | models.Q(
                    status__in=["submitted", "reviewed"], submitted_at__isnull=False
                ),
                name="coursework_submission_state",
            ),
        ]


class Feedback(TimestampedModel):
    submission = models.ForeignKey(
        Submission, on_delete=models.CASCADE, related_name="feedback"
    )
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    request_id = models.UUIDField()
    payload_hash = models.CharField(max_length=64)
    kind = models.CharField(
        max_length=10, choices=[("ai", "AI assistance"), ("human", "Human review")]
    )
    mode = models.CharField(max_length=12, default="guidance")
    state = models.CharField(
        max_length=12,
        default="running",
        choices=[(x, x) for x in ["running", "completed", "failed"]],
    )
    text = models.TextField(blank=True)
    score = models.PositiveSmallIntegerField(null=True)
    rubric_scores = models.JSONField(default=list)
    submission_revision = models.PositiveIntegerField()
    deadline = models.DateTimeField()
    error_code = models.CharField(max_length=80, blank=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["actor", "request_id"], name="coursework_feedback_request"
            ),
            models.CheckConstraint(
                condition=models.Q(score__isnull=True) | models.Q(score__lte=100),
                name="coursework_feedback_score",
            ),
        ]
