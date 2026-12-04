import uuid

from django.conf import settings
from django.db import models
from pgvector.django import VectorField

from common.models import TimestampedModel


class Document(TimestampedModel):
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    subject = models.ForeignKey('knowledge.Subject', null=True, blank=True, on_delete=models.PROTECT)
    topic = models.ForeignKey('knowledge.Topic', null=True, blank=True, on_delete=models.PROTECT)
    name = models.CharField(max_length=200)
    storage_key = models.CharField(max_length=500, editable=False)
    file_type = models.CharField(max_length=10)
    size = models.PositiveBigIntegerField()
    sha256 = models.CharField(max_length=64)
    state = models.CharField(
        max_length=12,
        choices=[
            (x, x) for x in ["pending", "processing", "completed", "failed", "deleting"]
        ],
        default="pending",
        db_index=True,
    )
    scan_status = models.CharField(max_length=16, default="pending")
    generation = models.UUIDField(default=uuid.uuid4)
    error_code = models.CharField(max_length=80, blank=True)
    page_count = models.PositiveIntegerField(default=0)
    embedding_model = models.CharField(max_length=200, blank=True)
    embedding_dimensions = models.PositiveIntegerField(null=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [models.Index(fields=["owner", "state"])]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(
                    state__in=[
                        "pending",
                        "processing",
                        "completed",
                        "failed",
                        "deleting",
                    ]
                ),
                name="valid_document_state",
            )
        ]


class ProcessingJob(TimestampedModel):
    document = models.ForeignKey(
        Document, on_delete=models.CASCADE, related_name="jobs"
    )
    generation = models.UUIDField()
    state = models.CharField(max_length=12, default="pending")
    error_code = models.CharField(max_length=80, blank=True)
    attempts = models.PositiveIntegerField(default=0)
    lease_until = models.DateTimeField(null=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(
                    state__in=["pending", "processing", "completed", "failed"]
                ),
                name="valid_processing_job_state",
            ),
            models.UniqueConstraint(
                fields=["document", "generation"], name="unique_document_job"
            ),
        ]


class Chunk(TimestampedModel):
    document = models.ForeignKey(
        Document, on_delete=models.CASCADE, related_name="chunks"
    )
    generation = models.UUIDField()
    position = models.PositiveIntegerField()
    page = models.PositiveIntegerField()
    heading = models.CharField(max_length=300, blank=True)
    text = models.TextField()
    embedding = VectorField()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["document", "generation", "position"],
                name="unique_document_chunk",
            )
        ]


class DocumentAnswer(TimestampedModel):
    conversation = models.ForeignKey('DocumentConversation', null=True, blank=True, on_delete=models.CASCADE, related_name='answers')
    documents = models.ManyToManyField(Document, related_name='scoped_answers', blank=True)
    source_generations = models.JSONField(default=dict)
    kind = models.CharField(max_length=10, default='ask', choices=[('ask', 'ask'), ('summary', 'summary'), ('compare', 'compare')])
    document = models.ForeignKey(
        Document, on_delete=models.CASCADE, related_name="answers"
    )
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    request_id = models.UUIDField()
    payload_hash = models.CharField(max_length=64)
    question = models.TextField()
    answer = models.TextField(blank=True)
    sources = models.JSONField(default=list)
    state = models.CharField(max_length=12, default="running")
    error_code = models.CharField(max_length=80, blank=True)
    deadline = models.DateTimeField()
    generation = models.UUIDField()

    class Meta:
        ordering = ["-created_at", "-id"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(state__in=["running", "completed", "failed"]),
                name="valid_document_answer_state",
            ),
            models.UniqueConstraint(
                fields=["owner", "request_id"], name="unique_document_answer"
            ),
        ]


class DocumentConversation(TimestampedModel):
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    title = models.CharField(max_length=200)
    documents = models.ManyToManyField(Document, related_name='conversations')

    class Meta:
        ordering = ['-updated_at', '-id']
