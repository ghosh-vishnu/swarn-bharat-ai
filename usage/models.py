from django.conf import settings
from django.db import models

from common.models import TimestampedModel


class UsageWindow(TimestampedModel):
    """Phase 2 operational safety limit; billing entitlements are Phase 5."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    day = models.DateField()
    reserved_requests = models.PositiveIntegerField(default=0)
    successful_requests = models.PositiveIntegerField(default=0)
    failed_requests = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["user", "day"], name="unique_user_usage_day"
            ),
            models.CheckConstraint(
                condition=models.Q(
                    reserved_requests__gte=models.F("successful_requests")
                    + models.F("failed_requests")
                ),
                name="usage_completions_within_reservations",
            ),
        ]


class UsageAttempt(TimestampedModel):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True
    )
    request_id = models.UUIDField(db_index=True)
    feature = models.CharField(max_length=30)
    model = models.ForeignKey("ai_providers.ModelConfig", on_delete=models.PROTECT, null=True)
    provider_code = models.CharField(max_length=20)
    model_name = models.CharField(max_length=150)
    prompt_version_id = models.UUIDField(null=True)
    status = models.CharField(max_length=16, default="running")
    input_tokens = models.PositiveIntegerField(null=True)
    output_tokens = models.PositiveIntegerField(null=True)
    input_rate = models.DecimalField(max_digits=14, decimal_places=6, null=True)
    output_rate = models.DecimalField(max_digits=14, decimal_places=6, null=True)
    currency = models.CharField(max_length=3, blank=True)
    estimated_cost = models.DecimalField(max_digits=20, decimal_places=10, null=True)
    latency_ms = models.PositiveIntegerField(default=0)
    error_code = models.CharField(max_length=40, blank=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [models.Index(fields=["user", "created_at"])]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(
                    status__in=[
                        "running",
                        "completed",
                        "failed",
                        "partial",
                        "cancelled",
                    ]
                ),
                name="valid_usage_attempt_status",
            )
        ]
