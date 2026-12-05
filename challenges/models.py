from django.conf import settings
from django.db import models

from common.models import TimestampedModel


class Challenge(TimestampedModel):
    author = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="authored_challenges",
    )
    publisher = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        on_delete=models.PROTECT,
        related_name="published_challenges",
    )
    title = models.CharField(max_length=200)
    description = models.TextField()
    instructions = models.TextField()
    industry = models.ForeignKey("careers.Industry", on_delete=models.PROTECT)
    skills = models.ManyToManyField("careers.IndustrySkill")
    reviewers = models.ManyToManyField(
        settings.AUTH_USER_MODEL, related_name="reviewable_challenges"
    )
    registration_closes_at = models.DateTimeField()
    submissions_open_at = models.DateTimeField()
    submissions_close_at = models.DateTimeField()
    max_team_size = models.PositiveSmallIntegerField(default=1)
    certificate_pass_percent = models.PositiveSmallIntegerField(default=60)
    rubric = models.JSONField()
    status = models.CharField(
        max_length=12,
        choices=[(s, s) for s in ["draft", "published", "closed", "cancelled"]],
        default="draft",
    )
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        ordering = ["-created_at", "id"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(
                    submissions_close_at__gt=models.F("submissions_open_at"),
                    registration_closes_at__lte=models.F("submissions_close_at"),
                ),
                name="challenge_valid_dates",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    max_team_size__gte=1,
                    max_team_size__lte=8,
                    certificate_pass_percent__lte=100,
                ),
                name="challenge_valid_limits",
            ),
        ]


class ChallengeRegistration(TimestampedModel):
    challenge = models.ForeignKey(
        Challenge, on_delete=models.PROTECT, related_name="registrations"
    )
    captain = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    request_id = models.UUIDField()
    payload_hash = models.CharField(max_length=64)
    team_name = models.CharField(max_length=100, blank=True)
    status = models.CharField(
        max_length=12,
        choices=[("active", "Active"), ("withdrawn", "Withdrawn")],
        default="active",
    )

    class Meta:
        ordering = ["created_at", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["captain", "request_id"],
                name="unique_challenge_registration_request",
            )
        ]


class ChallengeParticipant(TimestampedModel):
    challenge = models.ForeignKey(Challenge, on_delete=models.PROTECT)
    registration = models.ForeignKey(
        ChallengeRegistration, on_delete=models.PROTECT, related_name="participants"
    )
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    status = models.CharField(
        max_length=12, choices=[(s, s) for s in ["invited", "accepted", "withdrawn"]]
    )

    class Meta:
        ordering = ["created_at", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["challenge", "user"],
                condition=models.Q(status__in=["invited", "accepted"]),
                name="one_active_challenge_team_per_user",
            ),
            models.UniqueConstraint(
                fields=["registration", "user"], name="unique_registration_participant"
            ),
        ]


class ChallengeSubmission(TimestampedModel):
    registration = models.OneToOneField(
        ChallengeRegistration, on_delete=models.PROTECT, related_name="submission"
    )
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    request_id = models.UUIDField()
    payload_hash = models.CharField(max_length=64)
    text = models.TextField()
    links = models.JSONField(default=list)
    documents = models.ManyToManyField("documents.Document", blank=True)
    snapshot = models.JSONField()

    class Meta:
        ordering = ["-created_at", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["owner", "request_id"],
                name="unique_challenge_submission_request",
            )
        ]


class ChallengeReview(TimestampedModel):
    submission = models.OneToOneField(
        ChallengeSubmission, on_delete=models.PROTECT, related_name="review"
    )
    reviewer = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    request_id = models.UUIDField()
    payload_hash = models.CharField(max_length=64)
    rubric_scores = models.JSONField()
    score_percent = models.DecimalField(max_digits=5, decimal_places=2)
    feedback = models.TextField()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["reviewer", "request_id"],
                name="unique_challenge_review_request",
            ),
            models.CheckConstraint(
                condition=models.Q(score_percent__gte=0, score_percent__lte=100),
                name="challenge_score_range",
            ),
        ]


class ChallengeCertificate(TimestampedModel):
    review = models.ForeignKey(
        ChallengeReview, on_delete=models.PROTECT, related_name="certificates"
    )
    participant = models.ForeignKey(ChallengeParticipant, on_delete=models.PROTECT)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["review", "participant"],
                name="one_challenge_certificate_per_participant",
            )
        ]
