from django.conf import settings
from rest_framework import serializers

from .models import AnswerFeedback, ChatRun, Conversation, Message, MessageSource


class ChatSerializer(serializers.Serializer):
    request_id = serializers.UUIDField(
        help_text="Stable client-generated UUID. Reuse only for an identical request."
    )
    message = serializers.CharField(max_length=12000)
    conversation_id = serializers.UUIDField(required=False, allow_null=True)
    mode = serializers.ChoiceField(choices=["tutor", "knowledge"], default="tutor")
    subject_id = serializers.UUIDField(required=False, allow_null=True)
    topic_id = serializers.UUIDField(required=False, allow_null=True)
    level = serializers.ChoiceField(
        choices=["beginner", "intermediate", "advanced"], required=False
    )
    language = serializers.ChoiceField(choices=["en", "hi", "hinglish"], required=False)
    stream = serializers.BooleanField(default=False)
    answer_style = serializers.ChoiceField(choices=['simple', 'detailed', 'step_by_step', 'hint', 'exam'], default='detailed')
    content_id = serializers.UUIDField(required=False, allow_null=True)
    image_id = serializers.UUIDField(required=False, allow_null=True)

    def validate(self, attrs):
        if attrs["mode"] == "knowledge" and not (attrs.get("topic_id") or attrs.get('content_id')):
            raise serializers.ValidationError(
                {"topic_id": "Select a topic for knowledge Q&A."}
            )
        if settings.SUBSCRIPTIONS_ENFORCED and not (
            attrs.get("subject_id") or attrs.get("topic_id") or attrs.get('content_id') or attrs.get('conversation_id')
        ):
            raise serializers.ValidationError(
                {"subject_id": "Select a learning domain before starting a chat."}
            )
        return attrs


class CitationSerializer(serializers.ModelSerializer):
    class Meta:
        model = MessageSource
        fields = ["label", "content_version", "title", "references"]


class MessageSerializer(serializers.ModelSerializer):
    sources = CitationSerializer(many=True, read_only=True)
    images = serializers.PrimaryKeyRelatedField(many=True, read_only=True)

    class Meta:
        model = Message
        fields = [
            "id",
            "role",
            "position",
            "body",
            "status",
            "answer_kind",
            "sources",
            'images',
            "created_at",
        ]


class ConversationSerializer(serializers.ModelSerializer):
    class Meta:
        model = Conversation
        fields = ["id", "subject", "title", "saved", "created_at", "updated_at"]
        read_only_fields = ["id", 'subject', "created_at", "updated_at"]


class RunSerializer(serializers.ModelSerializer):
    request_id = serializers.UUIDField(source="idempotency_key", read_only=True)
    message = MessageSerializer(source="assistant_message", read_only=True)

    class Meta:
        model = ChatRun
        fields = [
            "request_id",
            "conversation",
            "state",
            "mode",
            "level",
            "language",
            "error_code",
            "message",
            "created_at",
        ]


class FeedbackSerializer(serializers.ModelSerializer):
    class Meta:
        model = AnswerFeedback
        fields = [
            "id",
            "message",
            "rating",
            "reported",
            "comment",
            "review_state",
            "reviewer",
            "resolution",
        ]
        read_only_fields = ["id", "review_state", "reviewer", "resolution"]

    def validate(self, attrs):
        message = attrs["message"]
        if (
            message.conversation.owner_id != self.context["request"].user.pk
            or message.role != "assistant"
            or message.status != "completed"
        ):
            raise serializers.ValidationError(
                {"message": "Feedback requires your own completed assistant answer."}
            )
        if attrs.get("reported") and not attrs.get("comment", "").strip():
            raise serializers.ValidationError(
                {"comment": "Explain the incorrect answer being reported."}
            )
        return attrs


class FeedbackReviewSerializer(serializers.Serializer):
    review_state = serializers.ChoiceField(choices=["resolved", "dismissed"])
    resolution = serializers.CharField(max_length=2000)


class FeedbackAdminSerializer(FeedbackSerializer):
    answer = MessageSerializer(source="message", read_only=True)
    question = serializers.CharField(
        source="message.run.user_message.body", read_only=True
    )
    prompt_version = serializers.UUIDField(
        source="message.run.prompt_version_id", read_only=True
    )

    class Meta(FeedbackSerializer.Meta):
        fields = FeedbackSerializer.Meta.fields + [
            "answer",
            "question",
            "prompt_version",
        ]
