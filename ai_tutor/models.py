from django.conf import settings
from django.db import models

from common.models import TimestampedModel


class Conversation(TimestampedModel):
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="conversations"
    )
    subject = models.ForeignKey(
        "knowledge.Subject",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="conversations",
    )
    title = models.CharField(max_length=160)
    saved = models.BooleanField(default=False)

    class Meta:
        ordering = ["-updated_at", "-id"]
        indexes = [models.Index(fields=["owner", "-updated_at"])]


class Message(TimestampedModel):
    images = models.ManyToManyField('TutorImage', blank=True, related_name='messages')
    conversation = models.ForeignKey(
        Conversation, on_delete=models.CASCADE, related_name="messages"
    )
    role = models.CharField(
        max_length=10, choices=[("user", "User"), ("assistant", "Assistant")]
    )
    position = models.PositiveIntegerField()
    body = models.TextField(blank=True)
    status = models.CharField(max_length=12, default="pending")
    answer_kind = models.CharField(max_length=20, default="general_ai")

    class Meta:
        ordering = ["position"]
        constraints = [
            models.UniqueConstraint(
                fields=["conversation", "position"], name="unique_message_position"
            ),
            models.CheckConstraint(
                condition=models.Q(role__in=["user", "assistant"]),
                name="valid_message_role",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    status__in=["pending", "completed", "failed", "cancelled"]
                ),
                name="valid_message_status",
            ),
        ]


class TutorImage(TimestampedModel):
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    storage_key = models.CharField(max_length=500)
    size = models.PositiveIntegerField()


class VoiceRequest(TimestampedModel):
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    request_id = models.UUIDField()
    kind = models.CharField(max_length=16, choices=[('transcription', 'Transcription'), ('speech', 'Speech')])
    state = models.CharField(max_length=12, default='running')
    input_hash = models.CharField(max_length=64)
    text = models.TextField(blank=True)
    storage_key = models.CharField(max_length=500, blank=True)
    error_code = models.CharField(max_length=40, blank=True)
    deadline = models.DateTimeField()
    usage_window = models.ForeignKey('usage.UsageWindow', null=True, on_delete=models.SET_NULL)
    attempt = models.OneToOneField('usage.UsageAttempt', null=True, on_delete=models.SET_NULL)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['owner', 'request_id'], name='unique_voice_request'),
                       models.CheckConstraint(condition=models.Q(state__in=['running', 'completed', 'failed'], kind__in=['transcription', 'speech']), name='valid_voice_state')]
        indexes = [models.Index(fields=['state', 'deadline'])]


class ChatRun(TimestampedModel):
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    conversation = models.ForeignKey(
        Conversation, on_delete=models.CASCADE, related_name="runs"
    )
    idempotency_key = models.UUIDField()
    payload_hash = models.CharField(max_length=64)
    user_message = models.OneToOneField(
        Message, on_delete=models.CASCADE, related_name="+"
    )
    assistant_message = models.OneToOneField(
        Message, on_delete=models.CASCADE, related_name="run"
    )
    prompt_version = models.ForeignKey(
        "prompts.PromptVersion", on_delete=models.PROTECT
    )
    usage_window = models.ForeignKey(
        "usage.UsageWindow", null=True, on_delete=models.SET_NULL
    )
    final_attempt = models.ForeignKey(
        "usage.UsageAttempt", null=True, on_delete=models.SET_NULL
    )
    state = models.CharField(max_length=12, default="running", db_index=True)
    mode = models.CharField(max_length=20)
    level = models.CharField(max_length=20)
    language = models.CharField(max_length=10)
    deadline = models.DateTimeField(db_index=True)
    error_code = models.CharField(max_length=40, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["owner", "idempotency_key"], name="unique_user_chat_request"
            ),
            models.UniqueConstraint(
                fields=["conversation"],
                condition=models.Q(state="running"),
                name="one_active_chat_per_conversation",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    state__in=["running", "completed", "failed", "cancelled"]
                ),
                name="valid_chat_run_state",
            ),
        ]


class MessageSource(TimestampedModel):
    message = models.ForeignKey(
        Message, on_delete=models.CASCADE, related_name="sources"
    )
    label = models.CharField(max_length=16)
    content_version = models.ForeignKey(
        "knowledge.ContentVersion", on_delete=models.PROTECT
    )
    title = models.CharField(max_length=200)
    references = models.JSONField(default=list)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["message", "label"], name="unique_message_source_label"
            )
        ]


class AnswerFeedback(TimestampedModel):
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    message = models.ForeignKey(
        Message, on_delete=models.CASCADE, related_name="feedback"
    )
    rating = models.CharField(
        max_length=10, choices=[("helpful", "Helpful"), ("unhelpful", "Unhelpful")]
    )
    reported = models.BooleanField(default=False)
    comment = models.CharField(max_length=2000, blank=True)
    review_state = models.CharField(max_length=12, default="open")
    reviewer = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+"
    )
    resolution = models.CharField(max_length=2000, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["owner", "message"], name="unique_owner_message_feedback"
            )
        ]
