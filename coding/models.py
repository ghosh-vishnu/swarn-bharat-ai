from django.conf import settings
from django.db import models

from common.models import TimestampedModel


class CodingQuestion(TimestampedModel):
    author = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    topic = models.ForeignKey(
        "knowledge.Topic", null=True, blank=True, on_delete=models.PROTECT
    )
    title = models.CharField(max_length=200)
    statement = models.TextField()
    difficulty = models.CharField(
        max_length=16,
        choices=[(x, x) for x in ["beginner", "intermediate", "advanced"]],
    )
    samples = models.JSONField(default=list)
    tests = models.JSONField(default=list)
    is_active = models.BooleanField(default=False)

    class Meta:
        ordering = ["title", "id"]


class Execution(TimestampedModel):
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    request_id = models.UUIDField()
    payload_hash = models.CharField(max_length=64)
    question = models.ForeignKey(CodingQuestion, null=True, on_delete=models.PROTECT)
    kind = models.CharField(
        max_length=12, choices=[("run", "Run"), ("submission", "Submission")]
    )
    language_id = models.PositiveIntegerField()
    source_code = models.TextField()
    stdin = models.TextField(blank=True)
    state = models.CharField(
        max_length=12,
        choices=[
            (x, x) for x in ["pending", "dispatching", "running", "completed", "failed"]
        ],
        default="pending",
        db_index=True,
    )
    cases = models.JSONField(default=list)
    provider_url = models.CharField(max_length=1000)
    result = models.JSONField(default=dict)
    deadline = models.DateTimeField()
    lease_until = models.DateTimeField(null=True)
    error_code = models.CharField(max_length=80, blank=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["owner", "request_id"], name="coding_request_key"
            )
        ]
