from rest_framework import serializers

from .models import ContentVersion, LearningContent, Subject, Topic, TopicRelation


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


class FormulaSerializer(serializers.Serializer):
    title = serializers.CharField(max_length=200)
    expression = serializers.CharField(max_length=2000)
    explanation = serializers.CharField(max_length=4000)


class DefinitionSerializer(serializers.Serializer):
    term = serializers.CharField(max_length=200)
    definition = serializers.CharField(max_length=4000)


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
            'node_type',
            "name",
            "slug",
            "description",
            "difficulty",
            "prerequisites",
            "position",
            "is_active",
        ]


class PublicTopicSerializer(TopicSerializer):
    prerequisites = serializers.SerializerMethodField()

    def get_prerequisites(self, obj) -> list[str]:
        from .models import visible_topic_ids
        if '_visible_topics' not in self.context:
            self.context['_visible_topics'] = visible_topic_ids()
        return [str(row.pk) for row in obj.prerequisites.all() if row.pk in self.context['_visible_topics']]


class ContentSerializer(serializers.ModelSerializer):
    class Meta:
        model = LearningContent
        fields = ["id", "topic", "is_active", "active_version"]
        read_only_fields = ["active_version"]


class ContentVersionSerializer(serializers.ModelSerializer):
    sources = SourceSerializer(many=True, max_length=30)
    code_examples = CodeExampleSerializer(many=True, max_length=20, required=False)
    formulas = FormulaSerializer(many=True, max_length=30, required=False)
    definitions = DefinitionSerializer(many=True, max_length=50, required=False)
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
            'formulas', 'definitions',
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


class PublishedVersionSerializer(ContentVersionSerializer):
    class Meta(ContentVersionSerializer.Meta):
        fields = [field for field in ContentVersionSerializer.Meta.fields if field not in ['author', 'reviewer', 'review_note']]


class PublishedContentSerializer(serializers.ModelSerializer):
    version = PublishedVersionSerializer(source="active_version", read_only=True)

    class Meta:
        model = LearningContent
        fields = ["id", "topic", "version", "updated_at"]


class TopicRelationSerializer(serializers.ModelSerializer):
    class Meta:
        model = TopicRelation
        fields = ['id', 'source', 'target', 'kind']

    def validate(self, attrs):
        source = attrs.get('source', getattr(self.instance, 'source', None))
        target = attrs.get('target', getattr(self.instance, 'target', None))
        if source == target:
            raise serializers.ValidationError('A topic cannot relate to itself.')
        if source.subject_id != target.subject_id:
            raise serializers.ValidationError('Explicit topic relationships must stay within one subject.')
        return attrs
