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
