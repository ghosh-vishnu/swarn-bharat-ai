from django.conf import settings
from django.db import models

from common.models import TimestampedModel


class AuditEvent(TimestampedModel):
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL
    )
    action = models.CharField(max_length=100, db_index=True)
    object_type = models.CharField(max_length=100)
    object_id = models.CharField(max_length=100)
    metadata = models.JSONField(default=dict)

    class Meta:
        ordering = ["-created_at", "-id"]


class LearningPolicy(TimestampedModel):
    name = models.CharField(max_length=100, unique=True, default="default")
    minimum_answers = models.PositiveIntegerField(default=3)
    weak_accuracy_percent = models.PositiveIntegerField(default=60)
    recommendation_limit = models.PositiveIntegerField(default=5)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(
                    minimum_answers__gt=0,
                    weak_accuracy_percent__lte=100,
                    recommendation_limit__gt=0,
                    recommendation_limit__lte=20,
                ),
                name="valid_learning_policy",
            )
        ]


class IntelligenceReport(TimestampedModel):
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='intelligence_reports')
    kind = models.CharField(max_length=16, choices=[('profile', 'Profile analysis'), ('dashboard', 'Dashboard personalization')])
    request_id = models.UUIDField()
    subject = models.ForeignKey('knowledge.Subject', null=True, blank=True, on_delete=models.PROTECT)
    state = models.CharField(max_length=12, choices=[('running', 'Running'), ('completed', 'Completed'), ('failed', 'Failed')], default='running')
    input_hash = models.CharField(max_length=64)
    result = models.JSONField(default=dict)
    error_code = models.CharField(max_length=40, blank=True)
    deadline = models.DateTimeField()
    valid_on = models.DateField()

    class Meta:
        ordering = ['-created_at', '-id']
        indexes = [models.Index(fields=['owner', 'kind', 'state', 'valid_on']), models.Index(fields=['state', 'deadline'])]
        constraints = [
            models.UniqueConstraint(fields=['owner', 'request_id'], name='unique_intelligence_request'),
            models.CheckConstraint(condition=models.Q(kind__in=['profile', 'dashboard'], state__in=['running', 'completed', 'failed']), name='intelligence_valid_state'),
        ]


class Notification(TimestampedModel):
    class Kind(models.TextChoices):
        SYSTEM = "system", "System"
        CALENDAR = "calendar", "Calendar reminder"
        STUDY = "study", "Study task reminder"
        LEARNING = 'learning', 'Personalized learning reminder'

    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="notifications"
    )
    kind = models.CharField(max_length=16, choices=Kind.choices)
    title = models.CharField(max_length=200)
    body = models.TextField()
    action_url = models.CharField(max_length=300, blank=True)
    deduplication_key = models.CharField(max_length=200)
    read_at = models.DateTimeField(null=True, blank=True)
    expires_at = models.DateTimeField(null=True, blank=True)
    event = models.ForeignKey(
        "student_tools.AcademicEvent", null=True, blank=True, on_delete=models.CASCADE
    )
    task = models.ForeignKey(
        "student_tools.StudyTask", null=True, blank=True, on_delete=models.CASCADE
    )
    source_updated_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [models.Index(fields=["owner", "read_at", "-created_at"])]
        constraints = [
            models.UniqueConstraint(
                fields=["owner", "deduplication_key"],
                name="unique_student_notification",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(kind="system", event__isnull=True, task__isnull=True)
                    | models.Q(kind='learning', event__isnull=True, task__isnull=True, expires_at__isnull=False)
                    | models.Q(
                        kind="calendar",
                        event__isnull=False,
                        task__isnull=True,
                        source_updated_at__isnull=False,
                    )
                    | models.Q(
                        kind="study",
                        task__isnull=False,
                        event__isnull=True,
                        source_updated_at__isnull=False,
                    )
                ),
                name="notification_valid_source",
            ),
        ]
