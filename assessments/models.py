from django.conf import settings
from django.db import models

from common.models import TimestampedModel


class Question(TimestampedModel):
    topic = models.ForeignKey(
        "knowledge.Topic", on_delete=models.PROTECT, related_name="questions"
    )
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
    kind = models.CharField(
        max_length=16,
        choices=[(x, x) for x in ["mcq", "short", "descriptive", "numerical", "technical"]],
    )
    difficulty = models.CharField(
        max_length=16,
        choices=[(x, x) for x in ["beginner", "intermediate", "advanced"]],
    )
    text = models.TextField()
    options = models.JSONField(default=list)
    correct_answer = models.JSONField()
    explanation = models.TextField()
    marks = models.DecimalField(max_digits=8, decimal_places=2, default=1)
    tags = models.JSONField(default=list)
    sources = models.JSONField(default=list)
    status = models.CharField(
        max_length=16,
        choices=[
            (x, x) for x in ["draft", "review", "published", "rejected", "archived"]
        ],
        default="draft",
        db_index=True,
    )
    review_note = models.TextField(blank=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(
                    status__in=["draft", "review", "published", "rejected", "archived"]
                ),
                name="valid_question_state",
            ),
            models.CheckConstraint(
                condition=models.Q(marks__gt=0), name="question_positive_marks"
            ),
            models.CheckConstraint(
                condition=~models.Q(status="published")
                | (
                    models.Q(reviewer__isnull=False)
                    & ~models.Q(reviewer=models.F("author"))
                ),
                name="question_independent_review",
            ),
        ]


class Assessment(TimestampedModel):
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    title = models.CharField(max_length=200)
    kind = models.CharField(max_length=10, choices=[("quiz", "Quiz"), ("mock", "Mock")])
    duration_seconds = models.PositiveIntegerField()
    negative_marks = models.DecimalField(max_digits=8, decimal_places=2, default=0)
    questions = models.JSONField(default=list)
    published = models.BooleanField(default=False)
    generated = models.BooleanField(default=False)
    request_id = models.UUIDField(null=True, blank=True)
    generation_hash = models.CharField(max_length=64, blank=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(duration_seconds__gt=0),
                name="assessment_positive_duration",
            ),
            models.CheckConstraint(
                condition=models.Q(negative_marks__gte=0),
                name="assessment_nonnegative_penalty",
            ),
            models.UniqueConstraint(
                fields=["owner", "request_id"], name="unique_quiz_generation"
            ),
        ]


class Attempt(TimestampedModel):
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    assessment = models.ForeignKey(Assessment, on_delete=models.PROTECT)
    request_id = models.UUIDField()
    deadline = models.DateTimeField()
    submitted_at = models.DateTimeField(null=True, blank=True)
    state = models.CharField(
        max_length=12,
        choices=[("running", "Running"), ("submitted", "Submitted")],
        default="running",
    )
    questions = models.JSONField()
    result = models.JSONField(default=dict)
    negative_marks = models.DecimalField(max_digits=8, decimal_places=2, default=0)

    class Meta:
        ordering = ["-created_at", "-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["owner", "request_id"], name="unique_attempt_request"
            ),
            models.CheckConstraint(
                condition=models.Q(state="running", submitted_at__isnull=True)
                | models.Q(state="submitted", submitted_at__isnull=False),
                name="attempt_valid_state",
            ),
        ]
        indexes = [models.Index(fields=["state", "deadline"])]


class Response(TimestampedModel):
    attempt = models.ForeignKey(
        Attempt, on_delete=models.CASCADE, related_name="responses"
    )
    question_id = models.UUIDField()
    answer = models.JSONField(null=True)
    marked_for_review = models.BooleanField(default=False)
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["attempt", "question_id"], name="one_response_per_question"
            )
        ]


class PracticeAnswer(TimestampedModel):
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    question = models.ForeignKey(Question, on_delete=models.PROTECT)
    topic = models.ForeignKey("knowledge.Topic", on_delete=models.PROTECT)
    request_id = models.UUIDField()
    answer = models.JSONField()
    correct = models.BooleanField(null=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["owner", "request_id"], name="unique_practice_request"
            )
        ]


class QuizGeneration(TimestampedModel):
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    request_id = models.UUIDField()
    payload_hash = models.CharField(max_length=64)
    state = models.CharField(max_length=12, default="running")
    deadline = models.DateTimeField()
    error_code = models.CharField(max_length=80, blank=True)
    assessment = models.ForeignKey(Assessment, null=True, on_delete=models.PROTECT)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(state__in=["running", "completed", "failed"]),
                name="valid_quiz_generation_state",
            ),
            models.UniqueConstraint(
                fields=["owner", "request_id"], name="unique_generation_request"
            ),
        ]
