from django.db.models import Q
from django.utils import timezone
from rest_framework import serializers

from accounts.models import User
from careers.models import Industry, IndustrySkill

from .models import Challenge, ChallengeSubmission


class ChallengeSerializer(serializers.ModelSerializer):
    reviewers = serializers.PrimaryKeyRelatedField(
        queryset=User.objects.filter(is_active=True, status="active")
        .filter(
            Q(is_superuser=True) | Q(groups__name__in=["admin", "content_reviewer"])
        )
        .distinct(),
        many=True,
        allow_empty=False,
        write_only=True,
    )
    industry = serializers.PrimaryKeyRelatedField(
        queryset=Industry.objects.filter(is_active=True)
    )
    skills = serializers.PrimaryKeyRelatedField(
        queryset=IndustrySkill.objects.filter(is_active=True),
        many=True,
        allow_empty=False,
    )
    max_team_size = serializers.IntegerField(min_value=1, max_value=8, default=1)
    certificate_pass_percent = serializers.IntegerField(
        min_value=1, max_value=100, default=60
    )

    class Meta:
        model = Challenge
        fields = "__all__"
        read_only_fields = [
            "id",
            "author",
            "publisher",
            "status",
            "revision",
            "created_at",
            "updated_at",
        ]

    def validate_rubric(self, value):
        if not isinstance(value, list) or not 1 <= len(value) <= 10:
            raise serializers.ValidationError("Provide 1–10 weighted review criteria.")
        criteria, keys = [], set()
        for item in value:
            if not isinstance(item, dict) or set(item) != {"key", "label", "weight"}:
                raise serializers.ValidationError(
                    "Each criterion requires key, label and weight."
                )
            key = serializers.SlugField(max_length=40).run_validation(item["key"])
            label = serializers.CharField(max_length=200).run_validation(item["label"])
            weight = serializers.IntegerField(
                min_value=1, max_value=100
            ).run_validation(item["weight"])
            if key in keys:
                raise serializers.ValidationError("Criterion keys must be unique.")
            keys.add(key)
            criteria.append({"key": key, "label": label, "weight": weight})
        if sum(item["weight"] for item in criteria) != 100:
            raise serializers.ValidationError("Criterion weights must total 100.")
        return criteria

    def validate(self, attrs):
        if (
            self.context["request"].user in attrs["reviewers"]
            or len(attrs["reviewers"]) > 10
        ):
            raise serializers.ValidationError(
                "Assign 1–10 independent challenge reviewers."
            )
        if attrs["registration_closes_at"] <= timezone.now():
            raise serializers.ValidationError(
                "Registration close must be in the future."
            )
        if (
            attrs["submissions_close_at"] <= attrs["submissions_open_at"]
            or attrs["registration_closes_at"] > attrs["submissions_close_at"]
        ):
            raise serializers.ValidationError("Invalid registration/submission dates.")
        return attrs


class ChallengeStatusSerializer(serializers.Serializer):
    revision = serializers.IntegerField(min_value=1)
    status = serializers.ChoiceField(choices=["published", "closed", "cancelled"])


class RegistrationInputSerializer(serializers.Serializer):
    action = serializers.ChoiceField(
        choices=["create", "accept", "decline", "withdraw"], default="create"
    )
    request_id = serializers.UUIDField(required=False)
    registration_id = serializers.UUIDField(required=False)
    team_name = serializers.CharField(max_length=100, required=False, allow_blank=True)
    member_ids = serializers.ListField(
        child=serializers.UUIDField(), max_length=7, default=list
    )

    def validate(self, attrs):
        if attrs["action"] == "create" and "request_id" not in attrs:
            raise serializers.ValidationError(
                "request_id is required for registration."
            )
        if attrs["action"] != "create" and "registration_id" not in attrs:
            raise serializers.ValidationError(
                "registration_id is required for this action."
            )
        if len(set(attrs["member_ids"])) != len(attrs["member_ids"]):
            raise serializers.ValidationError("Duplicate team member.")
        return attrs


class ChallengeSubmissionInputSerializer(serializers.Serializer):
    request_id = serializers.UUIDField()
    registration_id = serializers.UUIDField()
    text = serializers.CharField(max_length=50000)
    links = serializers.ListField(
        child=serializers.URLField(max_length=1000), max_length=10, default=list
    )
    document_ids = serializers.ListField(
        child=serializers.UUIDField(), max_length=5, default=list
    )

    def validate_links(self, values):
        if any(not value.startswith("https://") for value in values):
            raise serializers.ValidationError("Only HTTPS artifact links are allowed.")
        return values

    def validate_document_ids(self, values):
        if len(set(values)) != len(values):
            raise serializers.ValidationError("Duplicate attachment.")
        return values


class ChallengeReviewInputSerializer(serializers.Serializer):
    request_id = serializers.UUIDField()
    rubric_scores = serializers.DictField(
        child=serializers.IntegerField(min_value=0, max_value=100), allow_empty=False
    )
    feedback = serializers.CharField(max_length=10000)


class ChallengeSubmissionSerializer(serializers.ModelSerializer):
    evaluation = serializers.SerializerMethodField()
    source_currently_valid = serializers.SerializerMethodField()

    def get_source_currently_valid(self, obj) -> bool:
        from .views import source_valid

        return source_valid(obj)

    class Meta:
        model = ChallengeSubmission
        exclude = ["payload_hash"]
        read_only_fields = [field.name for field in ChallengeSubmission._meta.fields]

    def get_evaluation(self, obj) -> dict | None:
        from .models import ChallengeReview

        review = ChallengeReview.objects.filter(submission=obj).first()
        if not review:
            return None
        return {
            "id": str(review.pk),
            "reviewer_id": str(review.reviewer_id),
            "rubric_scores": review.rubric_scores,
            "score_percent": str(review.score_percent),
            "feedback": review.feedback,
            "created_at": review.created_at,
        }
