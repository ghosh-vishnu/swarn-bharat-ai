from drf_spectacular.utils import extend_schema_field, extend_schema_serializer
from rest_framework import serializers

from knowledge.models import visible_topic_ids

from .models import Assessment, Attempt, PracticeAnswer, Question, Response
from .services import public_questions, validate_question


class QuestionSerializer(serializers.ModelSerializer):
    subject = serializers.UUIDField(source='topic.subject_id', read_only=True)
    topic_name = serializers.CharField(source='topic.name', read_only=True)
    subject_name = serializers.CharField(source='topic.subject.name', read_only=True)
    class Meta:
        model = Question
        fields = [
            "id",
            "topic",
            "kind",
            "difficulty",
            "text",
            "options",
            "marks",
            "tags",
            'subject', 'subject_name', 'topic_name',
        ]


class QuestionAdminSerializer(serializers.ModelSerializer):
    expected_updated_at = serializers.DateTimeField(write_only=True, required=False)
    class Meta:
        model = Question
        fields = "__all__"
        read_only_fields = [
            "author",
            "reviewer",
            "status",
            "review_note",
            "created_at",
            "updated_at",
        ]

    def validate(self, attrs):
        if self.instance and self.instance.status in {
            "review",
            "published",
            "archived",
        }:
            raise serializers.ValidationError(
                "Submitted/published/archived questions cannot be edited; create a new draft."
            )
        data = {
            k: attrs.get(k, getattr(self.instance, k, None))
            for k in [
                "text",
                "kind",
                "difficulty",
                "options",
                "correct_answer",
                "explanation",
                "marks",
            ]
        }
        if data["marks"] is None:
            data["marks"] = 1
        validate_question(data)
        topic = attrs.get("topic", getattr(self.instance, "topic", None))
        if topic and topic.pk not in visible_topic_ids():
            raise serializers.ValidationError("Topic must be active.")
        sources = attrs.get("sources", getattr(self.instance, "sources", []))
        validate_sources(sources)
        tags = attrs.get("tags", getattr(self.instance, "tags", []))
        if (
            not isinstance(tags, list)
            or len(tags) > 30
            or any(not isinstance(t, str) or len(t) > 100 for t in tags)
        ):
            raise serializers.ValidationError("Invalid tags.")
        return attrs


def validate_sources(sources):
    if not isinstance(sources, list) or len(sources) > 20:
        raise serializers.ValidationError({'sources': 'Provide at most 20 sources.'})
    for source in sources:
        if not isinstance(source, dict) or any(
            not isinstance(source.get(key), str) or not source[key].strip() or len(source[key]) > limit
            for key, limit in [('title', 1000), ('license', 500), ('attribution', 2000)]
        ):
            raise serializers.ValidationError({'sources': 'Each source needs bounded title, license and attribution.'})
        if source.get('url'):
            serializers.URLField(max_length=2000).run_validation(source['url'])


class QuestionFilterSerializer(serializers.Serializer):
    subject = serializers.UUIDField(required=False)
    chapter = serializers.UUIDField(required=False)
    topic = serializers.UUIDField(required=False)
    difficulty = serializers.ChoiceField(choices=['beginner', 'intermediate', 'advanced'], required=False)
    kind = serializers.ChoiceField(choices=['mcq', 'short', 'descriptive', 'numerical', 'technical'], required=False)
    status = serializers.ChoiceField(choices=['draft', 'review', 'published', 'rejected', 'archived'], required=False)
    search = serializers.CharField(max_length=200, required=False, allow_blank=True)
    tag = serializers.CharField(max_length=100, required=False)


class PracticeSerializer(serializers.Serializer):
    request_id = serializers.UUIDField()
    answer = serializers.JSONField()


class PracticeHistorySerializer(serializers.ModelSerializer):
    class Meta:
        model = PracticeAnswer
        fields = ["id", "question", "topic", "answer", "correct", "created_at"]


class ReviewSerializer(serializers.Serializer):
    note = serializers.CharField(
        max_length=4000, required=False, allow_blank=True, default=""
    )


class AssessmentSerializer(serializers.ModelSerializer):
    questions = serializers.SerializerMethodField()

    class Meta:
        model = Assessment
        fields = [
            "id",
            "title",
            "kind",
            "duration_seconds",
            "negative_marks",
            "questions",
            "generated",
            "published",
            "created_at",
        ]

    @extend_schema_field(serializers.ListField(child=serializers.DictField()))
    def get_questions(self, obj):
        return public_questions(obj.questions)


class AssessmentCreateSerializer(serializers.Serializer):
    request_id = serializers.UUIDField(required=False)
    title = serializers.CharField(max_length=200)
    kind = serializers.ChoiceField(choices=["quiz", "mock"])
    duration_seconds = serializers.IntegerField(min_value=30, max_value=14400)
    negative_marks = serializers.DecimalField(
        max_digits=8, decimal_places=2, min_value=0, default=0
    )
    question_ids = serializers.ListField(
        child=serializers.UUIDField(), min_length=1, max_length=200
    )
    published = serializers.BooleanField(default=False)

    def validate_question_ids(self, value):
        if len(value) != len(set(value)):
            raise serializers.ValidationError("Duplicate questions.")
        return value


class StartSerializer(serializers.Serializer):
    assessment_id = serializers.UUIDField()
    request_id = serializers.UUIDField()


class AutosaveSerializer(serializers.Serializer):
    answer = serializers.JSONField(allow_null=True)
    marked_for_review = serializers.BooleanField(default=False)
    revision = serializers.IntegerField(min_value=1)


class BatchResponseSerializer(AutosaveSerializer):
    question_id = serializers.UUIDField()


class BatchAutosaveSerializer(serializers.Serializer):
    responses = BatchResponseSerializer(many=True, min_length=1, max_length=200)

    def validate_responses(self, value):
        if len({row['question_id'] for row in value}) != len(value):
            raise serializers.ValidationError('Duplicate question IDs.')
        return value


class ResponseSerializer(serializers.ModelSerializer):
    class Meta:
        model = Response
        fields = [
            "question_id",
            "answer",
            "marked_for_review",
            "revision",
            "updated_at",
        ]


@extend_schema_serializer(component_name="AssessmentAttempt")
class AttemptSerializer(serializers.ModelSerializer):
    questions = serializers.SerializerMethodField()
    server_time = serializers.SerializerMethodField()
    assessment_title = serializers.CharField(source='assessment.title', read_only=True)
    generated = serializers.BooleanField(source='assessment.generated', read_only=True)
    responses = ResponseSerializer(many=True, read_only=True)

    class Meta:
        model = Attempt
        fields = [
            "id",
            "assessment",
            "deadline",
            "state",
            "submitted_at",
            "questions",
            "responses",
            "created_at",
            'server_time', 'assessment_title', 'negative_marks', 'generated',
        ]

    @extend_schema_field(serializers.ListField(child=serializers.DictField()))
    def get_questions(self, obj):
        return public_questions(obj.questions)

    @extend_schema_field(serializers.DateTimeField())
    def get_server_time(self, obj):
        from django.utils import timezone
        return timezone.now()


class GenerateSerializer(serializers.Serializer):
    request_id = serializers.UUIDField()
    question_type = serializers.ChoiceField(choices=["mcq"], default="mcq")
    title = serializers.CharField(max_length=200)
    topic_id = serializers.UUIDField(required=False)
    subject_id = serializers.UUIDField(required=False)
    document_id = serializers.UUIDField(required=False)
    difficulty = serializers.ChoiceField(
        choices=["beginner", "intermediate", "advanced"]
    )
    count = serializers.IntegerField(min_value=1, max_value=30)
    duration_seconds = serializers.IntegerField(min_value=30, max_value=14400)
    language = serializers.ChoiceField(choices=["en", "hi", "hinglish"], default="en")


class BulkImportSerializer(serializers.Serializer):
    questions = QuestionAdminSerializer(many=True)

    def validate_questions(self, value):
        if not 1 <= len(value) <= 200:
            raise serializers.ValidationError("Import 1–200 questions per request.")
        if len({" ".join(q["text"].casefold().split()) for q in value}) != len(value):
            raise serializers.ValidationError("Duplicate questions in import.")
        return value
