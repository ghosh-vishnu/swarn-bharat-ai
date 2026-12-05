from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models

from common.models import TimestampedModel


class Task(models.TextChoices):
    COMMUNICATION = 'communication', 'Communication coaching'
    TUTOR = "tutor", "AI tutor"
    KNOWLEDGE = "knowledge", "Knowledge Q&A"
    DOCUMENT = "document", "Document Q&A"
    QUIZ = "quiz", "Quiz generation"
    RECOMMENDATION = "recommendation", "Learning recommendations"
    PROFILE = "profile", "Academic profile analysis"
    NOTES = "notes", "Notes and summaries"
    ASSIGNMENT = "assignment", "Assignment assistance"
    PROJECT = "project", "Project guidance"


class Provider(TimestampedModel):
    class Code(models.TextChoices):
        OPENAI = "openai", "OpenAI"
        GEMINI = "gemini", "Google Gemini"
        ANTHROPIC = "anthropic", "Anthropic"

    code = models.CharField(max_length=20, choices=Code.choices, unique=True)
    is_active = models.BooleanField(default=True)


class ModelConfig(TimestampedModel):
    provider = models.ForeignKey(
        Provider, on_delete=models.PROTECT, related_name="models"
    )
    name = models.CharField(max_length=100)
    model_id = models.CharField(max_length=150)
    is_active = models.BooleanField(default=True)
    supports_streaming = models.BooleanField(default=True)
    supports_vision = models.BooleanField(default=False)
    parameters = models.JSONField(default=dict)
    timeout_seconds = models.PositiveIntegerField(
        default=30, validators=[MinValueValidator(1), MaxValueValidator(120)]
    )
    max_retries = models.PositiveSmallIntegerField(
        default=1, validators=[MaxValueValidator(3)]
    )
    max_output_tokens = models.PositiveIntegerField(
        default=1024, validators=[MinValueValidator(1), MaxValueValidator(32000)]
    )
    max_context_chars = models.PositiveIntegerField(
        default=32000, validators=[MinValueValidator(1000), MaxValueValidator(500000)]
    )
    input_cost_per_million = models.DecimalField(
        max_digits=14,
        decimal_places=6,
        null=True,
        blank=True,
        validators=[MinValueValidator(0)],
    )
    output_cost_per_million = models.DecimalField(
        max_digits=14,
        decimal_places=6,
        null=True,
        blank=True,
        validators=[MinValueValidator(0)],
    )
    currency = models.CharField(max_length=3, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["provider", "model_id"], name="unique_provider_model"
            )
        ]


class TaskRoute(TimestampedModel):
    task = models.CharField(max_length=20, choices=Task.choices)
    model = models.ForeignKey(
        ModelConfig, on_delete=models.PROTECT, related_name="routes"
    )
    priority = models.PositiveIntegerField()
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["priority", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["task", "priority"], name="unique_task_route_priority"
            ),
            models.UniqueConstraint(
                fields=["task", "model"], name="unique_task_route_model"
            ),
        ]


class EvaluationSuite(TimestampedModel):
    author = models.ForeignKey("accounts.User", on_delete=models.PROTECT)
    name = models.CharField(max_length=150)
    version = models.PositiveIntegerField()
    prompt_version = models.ForeignKey("prompts.PromptVersion", on_delete=models.PROTECT)
    cases = models.JSONField()
    minimum_pass_percent = models.PositiveSmallIntegerField(default=80)

    class Meta:
        ordering = ["-created_at", "id"]
        constraints = [models.UniqueConstraint(fields=["name", "version"], name="unique_evaluation_suite_version")]


class EvaluationRun(TimestampedModel):
    actor = models.ForeignKey("accounts.User", on_delete=models.PROTECT)
    suite = models.ForeignKey(EvaluationSuite, on_delete=models.PROTECT)
    request_id = models.UUIDField()
    payload_hash = models.CharField(max_length=64)
    selected_models = models.ManyToManyField(ModelConfig)
    snapshot = models.JSONField()
    state = models.CharField(max_length=12, choices=[(s, s) for s in ["queued", "running", "completed", "failed"]], default="queued")
    deadline = models.DateTimeField(null=True)
    reviewed_by = models.ForeignKey("accounts.User", null=True, on_delete=models.PROTECT, related_name="reviewed_ai_evaluations")
    review_decision = models.CharField(max_length=12, choices=[("approved", "Approved"), ("rejected", "Rejected")], blank=True)
    review_reason = models.TextField(blank=True)

    class Meta:
        ordering = ["-created_at", "id"]
        constraints = [models.UniqueConstraint(fields=["actor", "request_id"], name="unique_ai_evaluation_request")]


class EvaluationResult(TimestampedModel):
    run = models.ForeignKey(EvaluationRun, on_delete=models.PROTECT, related_name="results")
    model = models.ForeignKey(ModelConfig, on_delete=models.PROTECT)
    case_index = models.PositiveSmallIntegerField()
    passed = models.BooleanField()
    checks = models.JSONField()
    output = models.TextField(blank=True)
    error_code = models.CharField(max_length=40, blank=True)
    latency_ms = models.PositiveIntegerField(default=0)
    request_id = models.UUIDField()

    class Meta:
        ordering = ["model_id", "case_index"]
        constraints = [models.UniqueConstraint(fields=["run", "model", "case_index"], name="unique_evaluation_case_result")]
