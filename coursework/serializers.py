from rest_framework import serializers

from common.permissions import IsContentReviewer
from knowledge.models import visible_topic_ids

from .models import Assignment, Feedback, Project, Submission


def validate_links(value):
    if not isinstance(value, list) or len(value) > 10:
        raise serializers.ValidationError("Provide at most 10 HTTP(S) links.")
    for link in value:
        serializers.URLField(max_length=1000).run_validation(link)
        if not link.lower().startswith(("https://", "http://")):
            raise serializers.ValidationError("Only HTTP(S) links are supported.")
    return value


class WorkSerializer(serializers.ModelSerializer):
    expected_updated_at = serializers.DateTimeField(write_only=True, required=False)
    description = serializers.CharField(
        max_length=20000, allow_blank=True, required=False
    )
    instructions = serializers.CharField(max_length=30000)

    def validate(self, attrs):
        subject = attrs.get("subject", getattr(self.instance, "subject", None))
        topic = attrs.get("topic", getattr(self.instance, "topic", None))
        if subject and not subject.is_active:
            raise serializers.ValidationError({"subject": "Select an active subject."})
        if topic:
            if topic.pk not in visible_topic_ids() or (
                subject and topic.subject_id != subject.pk
            ):
                raise serializers.ValidationError(
                    {"topic": "Select an available topic in this subject."}
                )
            attrs["subject"] = topic.subject
        if attrs.get(
            "status", getattr(self.instance, "status", "draft")
        ) == "published" and not IsContentReviewer().has_permission(
            self.context["request"], None
        ):
            raise serializers.ValidationError(
                {"status": "Only reviewers can publish catalogue work."}
            )
        if self.instance and self.instance.submissions.exists():
            for field in ["instructions", "subject", "topic", "rubric"]:
                if field in attrs and attrs[field] != getattr(self.instance, field):
                    raise serializers.ValidationError(
                        {
                            field: "Work with submissions is immutable. Create a new item for revised requirements."
                        }
                    )
        return attrs

    def validate_rubric(self, value):
        if not isinstance(value, list) or len(value) > 20:
            raise serializers.ValidationError("Provide at most 20 rubric criteria.")
        for row in value:
            if not isinstance(row, dict) or not all(
                isinstance(row.get(key), str) and 0 < len(row[key]) <= limit
                for key, limit in [("id", 40), ("label", 500)]
            ):
                raise serializers.ValidationError(
                    "Each criterion needs an id and label."
                )
            if type(row.get("weight")) is not int or not 1 <= row["weight"] <= 100:
                raise serializers.ValidationError(
                    "Criterion weights must be integers from 1 to 100."
                )
        if value and (
            sum(row["weight"] for row in value) != 100
            or len({row["id"] for row in value}) != len(value)
        ):
            raise serializers.ValidationError(
                "Distinct criteria must have weights totaling 100."
            )
        return value

    def validate_resources(self, value):
        return validate_links(value)

    class Meta:
        model = Assignment
        fields = "__all__"
        read_only_fields = ["id", "owner", "created_at", "updated_at"]


class AssignmentSerializer(WorkSerializer):
    pass


class ProjectSerializer(WorkSerializer):
    outcomes = serializers.ListField(
        child=serializers.CharField(max_length=500), max_length=30, required=False
    )

    class Meta(WorkSerializer.Meta):
        model = Project
        read_only_fields = WorkSerializer.Meta.read_only_fields + ["ai_generated"]

    def validate(self, attrs):
        attrs = super().validate(attrs)
        if (
            self.instance
            and self.instance.ai_generated
            and attrs.get("status") == "published"
        ):
            raise serializers.ValidationError(
                "AI project drafts need a separately reviewed catalogue entry before publication."
            )
        return attrs


class ProjectGenerateSerializer(serializers.Serializer):
    request_id = serializers.UUIDField()
    goal = serializers.CharField(max_length=5000)
    role = serializers.CharField(max_length=200, allow_blank=True, default="")
    topic_id = serializers.UUIDField(required=False)
    difficulty = serializers.ChoiceField(
        choices=["beginner", "intermediate", "advanced"]
    )
    language = serializers.ChoiceField(choices=["en", "hi", "hinglish"], default="en")


class SubmissionInputSerializer(serializers.Serializer):
    request_id = serializers.UUIDField()
    text = serializers.CharField(max_length=50000, allow_blank=True, default="")
    links = serializers.ListField(
        child=serializers.URLField(max_length=1000), max_length=10, default=list
    )
    document_ids = serializers.ListField(
        child=serializers.UUIDField(), max_length=5, default=list
    )
    status = serializers.ChoiceField(
        choices=["draft", "submitted"], default="submitted"
    )

    def validate_links(self, value):
        return validate_links(value)

    def validate(self, attrs):
        if not (attrs["text"].strip() or attrs["links"] or attrs["document_ids"]):
            raise serializers.ValidationError(
                "Provide submission text, a link or a document."
            )
        if len(set(attrs["document_ids"])) != len(attrs["document_ids"]):
            raise serializers.ValidationError("Duplicate document IDs.")
        return attrs


class SubmissionEditSerializer(serializers.Serializer):
    revision = serializers.IntegerField(min_value=1)
    text = serializers.CharField(max_length=50000, allow_blank=True, required=False)
    links = serializers.ListField(
        child=serializers.URLField(max_length=1000), max_length=10, required=False
    )
    document_ids = serializers.ListField(
        child=serializers.UUIDField(), max_length=5, required=False
    )
    status = serializers.ChoiceField(choices=["draft", "submitted"], required=False)

    def validate_links(self, value):
        return validate_links(value)


class CourseworkFeedbackSerializer(serializers.ModelSerializer):
    class Meta:
        model = Feedback
        fields = [
            "id",
            "actor",
            "request_id",
            "kind",
            "mode",
            "state",
            "text",
            "score",
            "rubric_scores",
            "submission_revision",
            "error_code",
            "created_at",
        ]
        read_only_fields = fields


class SubmissionSerializer(serializers.ModelSerializer):
    feedback = CourseworkFeedbackSerializer(many=True, read_only=True)

    class Meta:
        model = Submission
        fields = [
            "id",
            "owner",
            "assignment",
            "project",
            "request_id",
            "text",
            "links",
            "document_snapshot",
            "work_snapshot",
            "status",
            "revision",
            "submitted_at",
            "is_late",
            "feedback",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields


class RubricScoreSerializer(serializers.Serializer):
    id = serializers.CharField(max_length=40)
    score = serializers.IntegerField(min_value=0, max_value=100)


class FeedbackInputSerializer(serializers.Serializer):
    request_id = serializers.UUIDField()
    revision = serializers.IntegerField(min_value=1)
    kind = serializers.ChoiceField(choices=["ai", "human"], default="ai")
    mode = serializers.ChoiceField(
        choices=["guidance", "draft", "check"], default="guidance"
    )
    language = serializers.ChoiceField(choices=["en", "hi", "hinglish"], default="en")
    text = serializers.CharField(max_length=20000, required=False, allow_blank=True)
    score = serializers.IntegerField(
        min_value=0, max_value=100, required=False, allow_null=True
    )
    rubric_scores = RubricScoreSerializer(many=True, max_length=20, default=list)
