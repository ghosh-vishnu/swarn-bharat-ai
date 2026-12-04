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


class Note(TimestampedModel):
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='notes')
    topic = models.ForeignKey('knowledge.Topic', null=True, blank=True, on_delete=models.SET_NULL)
    title = models.CharField(max_length=200)
    body = models.TextField()
    tags = models.JSONField(default=list, blank=True)
    bookmarked = models.BooleanField(default=False)
    language = models.CharField(max_length=10, default='en', choices=[('en', 'English'), ('hi', 'Hindi'), ('hinglish', 'Hinglish')])
    style = models.CharField(max_length=16, default='manual', choices=[(x, x) for x in ['manual', 'short', 'detailed', 'exam', 'revision', 'personalized', 'comparison', 'diagram', 'mind_map']])
    content = models.JSONField(default=dict, blank=True)
    sources = models.JSONField(default=list, blank=True)
    ai_generated = models.BooleanField(default=False)
    user_edited = models.BooleanField(default=False)
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        ordering = ['-updated_at', '-id']
        indexes = [models.Index(fields=['owner', 'bookmarked', 'updated_at'])]
        constraints = [models.CheckConstraint(condition=models.Q(revision__gte=1), name='note_positive_revision')]


class NoteGeneration(TimestampedModel):
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='note_generations')
    subject = models.ForeignKey('knowledge.Subject', null=True, blank=True, on_delete=models.SET_NULL)
    note = models.OneToOneField(Note, null=True, blank=True, on_delete=models.SET_NULL, related_name='generation')
    prompt_version = models.ForeignKey('prompts.PromptVersion', on_delete=models.PROTECT)
    request_id = models.UUIDField()
    payload_hash = models.CharField(max_length=64)
    source_hash = models.CharField(max_length=64)
    payload = models.JSONField(default=dict)
    snapshot = models.JSONField(default=dict)
    state = models.CharField(max_length=12, default='queued', choices=[(x, x) for x in ['queued', 'running', 'completed', 'failed']])
    error_code = models.CharField(max_length=80, blank=True)
    deadline = models.DateTimeField()
    steps_completed = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ['-created_at', '-id']
        constraints = [
            models.UniqueConstraint(fields=['owner', 'request_id'], name='unique_note_generation_request'),
            models.CheckConstraint(condition=models.Q(state__in=['queued', 'running', 'completed', 'failed']), name='valid_note_generation_state'),
        ]
        indexes = [models.Index(fields=['state', 'deadline'])]
