from django.conf import settings
from django.db import models

from common.models import TimestampedModel


class PlatformPolicy(TimestampedModel):
    key = models.CharField(
        max_length=20, unique=True, default="default", editable=False
    )
    revision = models.PositiveIntegerField(default=1)
    registration_enabled = models.BooleanField(default=True)
    trial_enabled = models.BooleanField(default=True)
    trial_valid_days = models.PositiveSmallIntegerField(default=14)
    default_credit_rate = models.PositiveIntegerField(default=1)
    alert_failure_percent = models.PositiveSmallIntegerField(default=20)
    backup_max_age_hours = models.PositiveSmallIntegerField(default=48)


class SecurityEvent(TimestampedModel):
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL
    )
    kind = models.CharField(max_length=40, db_index=True)
    path = models.CharField(max_length=300, blank=True)
    client_hash = models.CharField(max_length=64, blank=True)
    deduplication_key = models.CharField(max_length=64, unique=True)
    occurrences = models.PositiveIntegerField(default=1)
    metadata = models.JSONField(default=dict)

    class Meta:
        ordering = ["-created_at", "-id"]


class OperationalAlert(TimestampedModel):
    key = models.CharField(max_length=100, unique=True)
    kind = models.CharField(max_length=40)
    summary = models.JSONField()
    state = models.CharField(
        max_length=12,
        choices=[(s, s) for s in ["pending", "sending", "sent", "failed"]],
        default="pending",
    )
    lease_until = models.DateTimeField(null=True)
    attempts = models.PositiveSmallIntegerField(default=0)
    error_code = models.CharField(max_length=40, blank=True)


class DatabaseBackup(TimestampedModel):
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL
    )
    status = models.CharField(
        max_length=12,
        choices=[(s, s) for s in ["queued", "running", "completed", "failed"]],
        default="queued",
    )
    storage_name = models.CharField(max_length=100, blank=True)
    sha256 = models.CharField(max_length=64, blank=True)
    size = models.PositiveBigIntegerField(default=0)
    completed_at = models.DateTimeField(null=True)
    verified_at = models.DateTimeField(null=True)
    verification_state = models.CharField(
        max_length=16,
        choices=[
            (s, s) for s in ["not_verified", "queued", "running", "verified", "failed"]
        ],
        default="not_verified",
    )
    error_code = models.CharField(max_length=40, blank=True)


class WorkerHeartbeat(TimestampedModel):
    key = models.CharField(max_length=40, unique=True, default="celery")
    last_seen_at = models.DateTimeField()
