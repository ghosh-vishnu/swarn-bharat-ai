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
