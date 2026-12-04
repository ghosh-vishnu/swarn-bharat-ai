from rest_framework import serializers

from .models import Chunk, Document, DocumentAnswer, DocumentConversation


class DocumentSerializer(serializers.ModelSerializer):
    class Meta:
        model = Document
        exclude = ["storage_key", "sha256"]
        read_only_fields = [f.name for f in Document._meta.fields]


class DocumentClassificationSerializer(serializers.ModelSerializer):
    class Meta:
        model = Document
        fields = ['subject', 'topic']

    def validate(self, attrs):
        from knowledge.models import visible_topic_ids
        subject = attrs.get('subject', getattr(self.instance, 'subject', None))
        topic = attrs.get('topic', getattr(self.instance, 'topic', None))
        if subject and not subject.is_active:
            raise serializers.ValidationError({'subject': 'Subject is inactive.'})
        if topic:
            if topic.pk not in visible_topic_ids():
                raise serializers.ValidationError({'topic': 'Topic is unavailable.'})
            if subject and subject.pk != topic.subject_id:
                raise serializers.ValidationError({'topic': 'Topic belongs to another subject.'})
            attrs['subject'] = topic.subject
        return attrs


class UploadSerializer(DocumentClassificationSerializer):
    file = serializers.FileField()

    class Meta(DocumentClassificationSerializer.Meta):
        fields = ['file', 'subject', 'topic']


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
            "kind", "conversation", "generation", "source_generations", "deadline",
        ]


class ChunkSerializer(serializers.ModelSerializer):
    class Meta:
        model = Chunk
        fields = ['id', 'position', 'page', 'heading', 'text', 'generation']


class DocumentConversationSerializer(serializers.ModelSerializer):
    documents = serializers.PrimaryKeyRelatedField(many=True, queryset=Document.objects.none())

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        request = self.context.get('request')
        if request and request.user.is_authenticated:
            self.fields['documents'].child_relation.queryset = Document.objects.filter(owner=request.user).exclude(state='deleting')

    def validate_documents(self, documents):
        if not 2 <= len(documents) <= 5 or len({doc.pk for doc in documents}) != len(documents):
            raise serializers.ValidationError('Choose two to five distinct documents.')
        if self.instance and {doc.pk for doc in documents} != set(self.instance.documents.values_list('pk', flat=True)):
            raise serializers.ValidationError('Create a new conversation to change its documents.')
        return documents

    class Meta:
        model = DocumentConversation
        fields = ['id', 'title', 'documents', 'created_at', 'updated_at']
        read_only_fields = ['id', 'created_at', 'updated_at']


class ConversationAskSerializer(AskSerializer):
    operation = serializers.ChoiceField(choices=['ask', 'compare'], default='ask')
