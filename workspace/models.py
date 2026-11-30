from django.conf import settings
from django.db import models

from common.models import TimestampedModel


class StudyItem(TimestampedModel):
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    kind = models.CharField(
        max_length=16,
        choices=[
            (x, x)
            for x in [
                "note",
                "revision",
                "topic",
                "question",
                "answer",
                "conversation",
                "document",
            ]
        ],
    )
    title = models.CharField(max_length=200)
    body = models.TextField(blank=True)
    due_at = models.DateTimeField(null=True, blank=True)
    completed = models.BooleanField(default=False)
    topic = models.ForeignKey(
        "knowledge.Topic", null=True, blank=True, on_delete=models.CASCADE
    )
    question = models.ForeignKey(
        "assessments.Question", null=True, blank=True, on_delete=models.CASCADE
    )
    answer = models.ForeignKey(
        "ai_tutor.Message", null=True, blank=True, on_delete=models.CASCADE
    )
    conversation = models.ForeignKey(
        "ai_tutor.Conversation", null=True, blank=True, on_delete=models.CASCADE
    )
    document = models.ForeignKey(
        "documents.Document", null=True, blank=True, on_delete=models.CASCADE
    )

    class Meta:
        ordering = ["-updated_at", "-id"]
        indexes = [models.Index(fields=["owner", "kind"])]
        constraints = [
            models.UniqueConstraint(
                fields=["owner", field],
                condition=models.Q(**{field + "__isnull": False}),
                name="unique_saved_" + field,
            )
            for field in ["topic", "question", "answer", "conversation", "document"]
        ]
