from django.db import models
from pgvector.django import VectorField
from rest_framework.exceptions import ValidationError

from common.models import TimestampedModel
from common.review import Revision


class Subject(TimestampedModel):
    name = models.CharField(max_length=120)
    slug = models.SlugField(unique=True)
    description = models.TextField(blank=True)
    is_active = models.BooleanField(default=True, db_index=True)
    position = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["position", "name", "id"]


class Topic(TimestampedModel):
    class Difficulty(models.TextChoices):
        BEGINNER = "beginner", "Beginner"
        INTERMEDIATE = "intermediate", "Intermediate"
        ADVANCED = "advanced", "Advanced"

    subject = models.ForeignKey(
        Subject, on_delete=models.PROTECT, related_name="topics"
    )
    parent = models.ForeignKey(
        "self",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="subtopics",
    )
    node_type = models.CharField(max_length=10, choices=[('chapter', 'Chapter'), ('topic', 'Topic')], default='topic')
    prerequisites = models.ManyToManyField(
        "self", symmetrical=False, blank=True, related_name="required_by"
    )
    name = models.CharField(max_length=160)
    slug = models.SlugField()
    description = models.TextField(blank=True)
    difficulty = models.CharField(
        max_length=16, choices=Difficulty.choices, default=Difficulty.BEGINNER
    )
    is_active = models.BooleanField(default=True)
    position = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["position", "name", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["subject", "slug"], name="unique_subject_topic_slug"
            )
        ]


class LearningContent(TimestampedModel):
    topic = models.ForeignKey(Topic, on_delete=models.PROTECT, related_name="contents")
    active_version = models.ForeignKey(
        "ContentVersion",
        null=True,
        editable=False,
        on_delete=models.PROTECT,
        related_name="+",
    )
    is_active = models.BooleanField(default=True)


class ContentVersion(Revision):
    content = models.ForeignKey(
        LearningContent, on_delete=models.CASCADE, related_name="versions"
    )
    title = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    explanation = models.TextField()
    code_examples = models.JSONField(default=list)
    formulas = models.JSONField(default=list)
    definitions = models.JSONField(default=list)
    tags = models.JSONField(default=list)
    sources = models.JSONField(default=list)
    ai_generated = models.BooleanField(default=False)

    class Meta:
        ordering = ["-number"]
        constraints = Revision._meta.constraints + [
            models.UniqueConstraint(
                fields=["content", "number"], name="unique_content_version"
            )
        ]

    def validate_publication(self):
        if not self.explanation.strip() or not self.sources:
            raise ValidationError(
                "Verified content needs an explanation and licensed source references."
            )


class TopicRelation(TimestampedModel):
    source = models.ForeignKey(Topic, on_delete=models.CASCADE, related_name='outgoing_relations')
    target = models.ForeignKey(Topic, on_delete=models.CASCADE, related_name='incoming_relations')
    kind = models.CharField(max_length=16, choices=[('related', 'Related'), ('application', 'Application'), ('extends', 'Extends')])

    class Meta:
        ordering = ['source_id', 'kind', 'target_id']
        constraints = [models.UniqueConstraint(fields=['source', 'target', 'kind'], name='unique_topic_relation'),
                       models.CheckConstraint(condition=~models.Q(source=models.F('target')), name='topic_relation_not_self')]


class AcademicEmbedding(TimestampedModel):
    version = models.OneToOneField(ContentVersion, null=True, blank=True, on_delete=models.CASCADE, related_name='search_embedding')
    question = models.OneToOneField('assessments.Question', null=True, blank=True, on_delete=models.CASCADE, related_name='search_embedding')
    model_name = models.CharField(max_length=200)
    dimensions = models.PositiveIntegerField()
    input_hash = models.CharField(max_length=64)
    embedding = VectorField()

    class Meta:
        constraints = [models.CheckConstraint(condition=(models.Q(version__isnull=False, question__isnull=True) | models.Q(version__isnull=True, question__isnull=False)), name='academic_embedding_one_source')]


def visible_topic_ids():
    rows = list(
        Topic.objects.filter(is_active=True, subject__is_active=True).values_list(
            "id", "parent_id"
        )
    )
    parents = dict(rows)
    visible = set()
    for topic_id in parents:
        current, visited = topic_id, set()
        while current is not None and current in parents and current not in visited:
            visited.add(current)
            current = parents[current]
        if current is None:
            visible.add(topic_id)
    return visible


def published_contents():
    return LearningContent.objects.filter(
        is_active=True,
        topic_id__in=visible_topic_ids(),
        active_version__status="published",
    ).select_related("active_version", "topic", "topic__subject")
