from django.conf import settings
from rest_framework import serializers

from knowledge.models import visible_topic_ids

from .models import CodingQuestion, Execution


class CaseSerializer(serializers.Serializer):
    stdin = serializers.CharField(
        max_length=16000, allow_blank=True, trim_whitespace=False
    )
    expected_output = serializers.CharField(
        max_length=16000, allow_blank=True, trim_whitespace=False
    )

    def validate(self, attrs):
        if any(
            len(value.encode()) > settings.CODING_STDIN_MAX_BYTES
            for value in attrs.values()
        ):
            raise serializers.ValidationError(
                "Test case input/output exceeds the byte limit."
            )
        return attrs


class CodingQuestionSerializer(serializers.ModelSerializer):
    class Meta:
        model = CodingQuestion
        fields = ["id", "topic", "title", "statement", "difficulty", "samples"]


class CodingQuestionAdminSerializer(serializers.ModelSerializer):
    statement = serializers.CharField(max_length=30000)
    samples = CaseSerializer(many=True, max_length=5)
    tests = CaseSerializer(many=True, min_length=1, max_length=20)

    class Meta:
        model = CodingQuestion
        fields = "__all__"
        read_only_fields = ["id", "author", "created_at", "updated_at"]

    def validate_topic(self, value):
        if value and value.pk not in visible_topic_ids():
            raise serializers.ValidationError("Topic is unavailable.")
        return value


class ExecutionInputSerializer(serializers.Serializer):
    request_id = serializers.UUIDField()
    language_id = serializers.IntegerField(min_value=1)
    source_code = serializers.CharField(max_length=64000, trim_whitespace=False)
    stdin = serializers.CharField(
        max_length=16000, allow_blank=True, default="", trim_whitespace=False
    )

    def validate(self, attrs):
        if (
            not attrs["source_code"].strip()
            or len(attrs["source_code"].encode()) > settings.CODING_SOURCE_MAX_BYTES
            or len(attrs["stdin"].encode()) > settings.CODING_STDIN_MAX_BYTES
        ):
            raise serializers.ValidationError(
                "Source/input exceeds the allowed byte limit or source is empty."
            )
        return attrs


class CodingSubmissionInputSerializer(ExecutionInputSerializer):
    question_id = serializers.UUIDField()


class ExecutionSerializer(serializers.ModelSerializer):
    class Meta:
        model = Execution
        fields = [
            "id",
            "request_id",
            "question",
            "kind",
            "language_id",
            "source_code",
            "stdin",
            "state",
            "result",
            "error_code",
            "deadline",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields
