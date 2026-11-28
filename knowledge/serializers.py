from rest_framework import serializers

from .models import ContentVersion, LearningContent, Subject, Topic


class SourceSerializer(serializers.Serializer):
    title = serializers.CharField(max_length=200)
    url = serializers.URLField(max_length=1000)
    license = serializers.CharField(max_length=200)
    attribution = serializers.CharField(max_length=500)


class CodeExampleSerializer(serializers.Serializer):
    language = serializers.CharField(max_length=40)
    code = serializers.CharField(max_length=20000, trim_whitespace=False)
    description = serializers.CharField(
        max_length=1000, required=False, allow_blank=True
    )


class SubjectSerializer(serializers.ModelSerializer):
    class Meta:
        model = Subject
        fields = ["id", "name", "slug", "description", "position", "is_active"]


class TopicSerializer(serializers.ModelSerializer):
    class Meta:
        model = Topic
        fields = [
            "id",
            "subject",
            "parent",
            "name",
            "slug",
            "description",
            "difficulty",
            "prerequisites",
            "position",
            "is_active",
        ]


class ContentSerializer(serializers.ModelSerializer):
    class Meta:
        model = LearningContent
        fields = ["id", "topic", "is_active", "active_version"]
        read_only_fields = ["active_version"]


class ContentVersionSerializer(serializers.ModelSerializer):
    sources = SourceSerializer(many=True, max_length=30)
    code_examples = CodeExampleSerializer(many=True, max_length=20, required=False)
    tags = serializers.ListField(
        child=serializers.CharField(max_length=60), max_length=30, required=False
    )
    explanation = serializers.CharField(max_length=100000)

    class Meta:
        model = ContentVersion
        fields = [
            "id",
            "content",
            "number",
            "status",
            "author",
            "reviewer",
            "review_note",
            "published_at",
            "title",
            "description",
            "explanation",
            "code_examples",
            "tags",
            "sources",
            "ai_generated",
        ]
        read_only_fields = [
            "number",
            "status",
            "author",
            "reviewer",
            "review_note",
            "published_at",
        ]


class PublishedContentSerializer(serializers.ModelSerializer):
    version = ContentVersionSerializer(source="active_version", read_only=True)

    class Meta:
        model = LearningContent
        fields = ["id", "topic", "version", "updated_at"]
