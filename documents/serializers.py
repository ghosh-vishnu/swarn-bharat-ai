from rest_framework import serializers

from .models import Document, DocumentAnswer


class DocumentSerializer(serializers.ModelSerializer):
    class Meta:
        model = Document
        exclude = ["storage_key", "sha256"]
        read_only_fields = [f.name for f in Document._meta.fields]


class UploadSerializer(serializers.Serializer):
    file = serializers.FileField()


class AskSerializer(serializers.Serializer):
    request_id = serializers.UUIDField()
    question = serializers.CharField(max_length=8000)
    language = serializers.ChoiceField(choices=["en", "hi", "hinglish"], default="en")


class SummarySerializer(serializers.Serializer):
    request_id = serializers.UUIDField()
    language = serializers.ChoiceField(choices=["en", "hi", "hinglish"], default="en")


class AnswerSerializer(serializers.ModelSerializer):
    class Meta:
        model = DocumentAnswer
        fields = [
            "id",
            "request_id",
            "question",
            "answer",
            "sources",
            "state",
            "error_code",
            "created_at",
        ]
