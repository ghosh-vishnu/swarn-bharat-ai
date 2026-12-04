from rest_framework import serializers

from .models import (
    CommunicationAssessment,
    CommunicationExercise,
    CommunicationPractice,
    InterviewSession,
)


class ExerciseSerializer(serializers.ModelSerializer):
    prompt = serializers.CharField(max_length=10000)

    class Meta:
        model = CommunicationExercise
        fields = "__all__"
        read_only_fields = ["id", "created_at", "updated_at"]

    def validate_role(self, value):
        if value and not (
            value.is_active and value.category.is_active and value.industry.is_active
        ):
            raise serializers.ValidationError("Role unavailable.")
        return value


class CommunicationAssessmentSerializer(serializers.ModelSerializer):
    class Meta:
        model = CommunicationAssessment
        read_only_fields = fields = [
            "id",
            "practice",
            "request_id",
            "state",
            "result",
            "error_code",
            "deadline",
            "created_at",
            "updated_at",
        ]


class CommunicationPracticeSerializer(serializers.ModelSerializer):
    prompt = serializers.CharField(max_length=10000, required=False)
    response = serializers.CharField(max_length=20000)
    self_rating = serializers.IntegerField(
        min_value=1, max_value=5, required=False, allow_null=True
    )
    language = serializers.ChoiceField(choices=["en", "hi", "hinglish"], default="en")
    exercise = serializers.PrimaryKeyRelatedField(
        queryset=CommunicationExercise.objects.filter(is_active=True),
        required=False,
        allow_null=True,
    )
    assessments = CommunicationAssessmentSerializer(many=True, read_only=True)

    class Meta:
        model = CommunicationPractice
        exclude = ["owner", "payload_hash"]
        read_only_fields = ["id", "created_at", "updated_at"]

    def validate(self, attrs):
        exercise = attrs.get("exercise")
        if exercise:
            from careers.views import visible_roles

            if (
                exercise.role_id
                and not visible_roles().filter(pk=exercise.role_id).exists()
            ):
                raise serializers.ValidationError({"exercise": "Exercise unavailable."})
            if attrs["category"] != exercise.category:
                raise serializers.ValidationError(
                    {"category": "Category must match exercise."}
                )
            attrs["prompt"] = exercise.prompt
        if not attrs.get("prompt"):
            raise serializers.ValidationError(
                {"prompt": "Provide a prompt or select an exercise."}
            )
        return attrs


class AssessmentInputSerializer(serializers.Serializer):
    request_id = serializers.UUIDField()
    practice_id = serializers.UUIDField()


class InterviewInputSerializer(serializers.Serializer):
    request_id = serializers.UUIDField()
    role_id = serializers.UUIDField(required=False, allow_null=True)
    difficulty = serializers.ChoiceField(
        choices=["beginner", "intermediate", "advanced"], default="beginner"
    )
    question_count = serializers.IntegerField(min_value=1, max_value=10, default=5)


class InterviewAnswerSerializer(serializers.Serializer):
    position = serializers.IntegerField(min_value=0, max_value=9)
    response = serializers.CharField(max_length=20000)
    self_rating = serializers.IntegerField(
        min_value=1, max_value=5, required=False, allow_null=True
    )


class InterviewSerializer(serializers.ModelSerializer):
    answers = serializers.SerializerMethodField()

    class Meta:
        model = InterviewSession
        fields = [
            "id",
            "request_id",
            "role",
            "difficulty",
            "questions",
            "state",
            "completed_at",
            "created_at",
            "answers",
        ]
        read_only_fields = fields

    def get_answers(self, obj) -> list[dict]:
        return [
            {
                "position": row.position,
                "practice": str(row.practice_id),
                "response": row.practice.response,
                "self_rating": row.practice.self_rating,
            }
            for row in obj.answers.select_related("practice")
        ]
