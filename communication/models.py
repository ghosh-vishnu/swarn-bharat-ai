from django.conf import settings
from django.db import models

from common.models import TimestampedModel


class CommunicationExercise(TimestampedModel):
    title = models.CharField(max_length=200)
    prompt = models.TextField()
    category = models.CharField(
        max_length=24,
        choices=[
            ("grammar", "Grammar"),
            ("vocabulary", "Vocabulary"),
            ("writing", "Writing"),
            ("interview", "Interview"),
            ("presentation", "Presentation"),
            ("discussion", "Discussion"),
        ],
    )
    difficulty = models.CharField(
        max_length=16,
        choices=[
            ("beginner", "Beginner"),
            ("intermediate", "Intermediate"),
            ("advanced", "Advanced"),
        ],
        default="beginner",
    )
    role = models.ForeignKey(
        "careers.CareerRole", null=True, blank=True, on_delete=models.PROTECT
    )
    is_active = models.BooleanField(default=False)

    class Meta:
        ordering = ["title", "id"]


class CommunicationPractice(TimestampedModel):
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    request_id = models.UUIDField()
    payload_hash = models.CharField(max_length=64)
    exercise = models.ForeignKey(
        CommunicationExercise, null=True, blank=True, on_delete=models.PROTECT
    )
    category = models.CharField(
        max_length=24, choices=CommunicationExercise._meta.get_field("category").choices
    )
    prompt = models.TextField()
    response = models.TextField()
    language = models.CharField(max_length=10, default="en")
    self_rating = models.PositiveSmallIntegerField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["owner", "request_id"],
                name="unique_communication_practice_request",
            ),
            models.CheckConstraint(
                condition=models.Q(self_rating__isnull=True)
                | models.Q(self_rating__gte=1, self_rating__lte=5),
                name="communication_self_rating_range",
            ),
        ]


class CommunicationAssessment(TimestampedModel):
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    practice = models.ForeignKey(
        CommunicationPractice, on_delete=models.CASCADE, related_name="assessments"
    )
    request_id = models.UUIDField()
    payload_hash = models.CharField(max_length=64)
    state = models.CharField(
        max_length=12,
        choices=[
            ("running", "Running"),
            ("completed", "Completed"),
            ("failed", "Failed"),
        ],
        default="running",
    )
    result = models.JSONField(default=dict)
    error_code = models.CharField(max_length=80, blank=True)
    deadline = models.DateTimeField()

    class Meta:
        ordering = ["-created_at", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["owner", "request_id"],
                name="unique_communication_assessment_request",
            )
        ]


class InterviewSession(TimestampedModel):
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    request_id = models.UUIDField()
    payload_hash = models.CharField(max_length=64)
    role = models.ForeignKey(
        "careers.CareerRole", null=True, blank=True, on_delete=models.PROTECT
    )
    difficulty = models.CharField(max_length=16, default="beginner")
    questions = models.JSONField(default=list)
    state = models.CharField(
        max_length=12,
        choices=[("active", "Active"), ("completed", "Completed")],
        default="active",
    )
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["owner", "request_id"], name="unique_interview_request"
            )
        ]


class InterviewResponse(TimestampedModel):
    session = models.ForeignKey(
        InterviewSession, on_delete=models.CASCADE, related_name="answers"
    )
    position = models.PositiveSmallIntegerField()
    practice = models.OneToOneField(CommunicationPractice, on_delete=models.PROTECT)

    class Meta:
        ordering = ["position", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["session", "position"], name="unique_interview_response"
            )
        ]
