from django.conf import settings
from rest_framework import serializers

from knowledge.models import visible_topic_ids
from .models import Note, NoteGeneration

LANGUAGES = [('en', 'English'), ('hi', 'Hindi'), ('hinglish', 'Hinglish')]


class NoteWriteSerializer(serializers.ModelSerializer):
    body = serializers.CharField(max_length=50000)
    tags = serializers.ListField(child=serializers.CharField(max_length=50), max_length=20, required=False)
    language = serializers.ChoiceField(choices=LANGUAGES, required=False)

    class Meta:
        model = Note
        fields = ['title', 'body', 'tags', 'bookmarked', 'topic', 'language', 'revision']
        read_only_fields = ['revision']

    def validate_topic(self, value):
        if value and value.pk not in visible_topic_ids():
            raise serializers.ValidationError('Select an available topic.')
        return value

    def validate_tags(self, value):
        return list(dict.fromkeys(value))


class NoteUpdateSerializer(NoteWriteSerializer):
    revision = serializers.IntegerField(min_value=1)

    class Meta(NoteWriteSerializer.Meta):
        read_only_fields = []


class NoteSourceSerializer(serializers.Serializer):
    kind = serializers.ChoiceField(choices=['text', 'topic', 'chapter', 'document', 'lecture'])
    id = serializers.UUIDField(required=False)
    title = serializers.CharField(max_length=200, required=False, default='')
    text = serializers.CharField(max_length=200000, required=False)
    page_from = serializers.IntegerField(min_value=1, required=False)
    page_to = serializers.IntegerField(min_value=1, required=False)

    def validate(self, attrs):
        kind = attrs['kind']
        if kind == 'text' and (not attrs.get('text') or 'id' in attrs):
            raise serializers.ValidationError('Text sources need text and no resource ID.')
        if kind != 'text' and not attrs.get('id'):
            raise serializers.ValidationError('Select a source resource ID.')
        if kind not in ['text', 'lecture'] and 'text' in attrs:
            raise serializers.ValidationError('Only text or reviewed lecture transcripts accept text.')
        if kind != 'document' and ('page_from' in attrs or 'page_to' in attrs):
            raise serializers.ValidationError('Page selection is only available for documents.')
        if attrs.get('page_to', attrs.get('page_from', 1)) < attrs.get('page_from', 1):
            raise serializers.ValidationError('The last page must be on or after the first page.')
        return attrs


class GenerateNoteSerializer(serializers.Serializer):
    request_id = serializers.UUIDField()
    subject = serializers.UUIDField(required=False)
    title = serializers.CharField(max_length=200, required=False, default='')
    sources = NoteSourceSerializer(many=True, min_length=1, max_length=5)
    style = serializers.ChoiceField(choices=[value for value, _ in Note._meta.get_field('style').choices if value != 'manual'], default='detailed')
    language = serializers.ChoiceField(choices=LANGUAGES, required=False)
    level = serializers.ChoiceField(choices=['beginner', 'intermediate', 'advanced'], required=False)
    exam_focus = serializers.CharField(max_length=1000, required=False, default='')

    def validate(self, attrs):
        if attrs['style'] == 'comparison' and len(attrs['sources']) < 2:
            raise serializers.ValidationError({'sources': 'Select at least two sources to compare.'})
        if sum(len(source.get('text', '')) for source in attrs['sources']) > settings.NOTES_MAX_SOURCE_CHARS:
            raise serializers.ValidationError({'sources': 'Combined source text exceeds the configured limit.'})
        return attrs


class CitedTextSerializer(serializers.Serializer):
    text = serializers.CharField(max_length=4000)
    source_ids = serializers.ListField(child=serializers.CharField(max_length=20), min_length=1, max_length=200)


class NoteSectionSerializer(serializers.Serializer):
    heading = serializers.CharField(max_length=200)
    body = serializers.CharField(max_length=6000)
    source_ids = serializers.ListField(child=serializers.CharField(max_length=20), min_length=1, max_length=200)


class NoteDefinitionSerializer(serializers.Serializer):
    term = serializers.CharField(max_length=200)
    definition = serializers.CharField(max_length=1500)
    source_ids = serializers.ListField(child=serializers.CharField(max_length=20), min_length=1, max_length=200)


class NoteFormulaSerializer(serializers.Serializer):
    title = serializers.CharField(max_length=200)
    expression = serializers.CharField(max_length=1000)
    explanation = serializers.CharField(max_length=1500)
    source_ids = serializers.ListField(child=serializers.CharField(max_length=20), min_length=1, max_length=200)


class ComparisonRowSerializer(serializers.Serializer):
    aspect = serializers.CharField(max_length=200)
    cells = serializers.ListField(child=serializers.CharField(max_length=1500), min_length=2, max_length=5)
    source_ids = serializers.ListField(child=serializers.CharField(max_length=20), min_length=1, max_length=200)


class ComparisonSerializer(serializers.Serializer):
    columns = serializers.ListField(child=serializers.CharField(max_length=150), min_length=2, max_length=5)
    rows = ComparisonRowSerializer(many=True, min_length=1, max_length=30)

    def validate(self, attrs):
        if len(set(attrs['columns'])) != len(attrs['columns']) or any(len(row['cells']) != len(attrs['columns']) for row in attrs['rows']):
            raise serializers.ValidationError('Each comparison row needs one cell per unique column.')
        return attrs


class GraphNodeSerializer(serializers.Serializer):
    id = serializers.RegexField(r'^[A-Za-z0-9_-]{1,30}$')
    label = serializers.CharField(max_length=150)
    source_ids = serializers.ListField(child=serializers.CharField(max_length=20), min_length=1, max_length=200)


class GraphEdgeSerializer(serializers.Serializer):
    source = serializers.CharField(max_length=30)
    target = serializers.CharField(max_length=30)
    label = serializers.CharField(max_length=100, required=False, allow_blank=True, default='')


class NoteGraphSerializer(serializers.Serializer):
    nodes = GraphNodeSerializer(many=True, min_length=1, max_length=30)
    edges = GraphEdgeSerializer(many=True, max_length=60)
    root = serializers.CharField(max_length=30, required=False)

    def validate(self, attrs):
        ids = {node['id'] for node in attrs['nodes']}
        edges = {(edge['source'], edge['target']) for edge in attrs['edges']}
        if len(ids) != len(attrs['nodes']) or len(edges) != len(attrs['edges']) or any(a not in ids or b not in ids or a == b for a, b in edges):
            raise serializers.ValidationError('Graph nodes must be unique and edges must reference distinct existing nodes.')
        if 'root' in attrs:
            root = attrs['root']
            if root not in ids or any(b == root for a, b in edges) or any(sum(b == node for a, b in edges) != 1 for node in ids - {root}):
                raise serializers.ValidationError('A mind map requires a root and one parent for every other node.')
            reached, pending = set(), [root]
            while pending:
                node = pending.pop()
                if node in reached:
                    raise serializers.ValidationError('Mind maps cannot contain cycles.')
                reached.add(node)
                pending.extend(b for a, b in edges if a == node)
            if reached != ids:
                raise serializers.ValidationError('Mind maps must be connected.')
        return attrs


class GeneratedNoteContentSerializer(serializers.Serializer):
    title = serializers.CharField(max_length=200)
    sections = NoteSectionSerializer(many=True, min_length=1, max_length=20)
    key_points = CitedTextSerializer(many=True, max_length=30)
    definitions = NoteDefinitionSerializer(many=True, max_length=30)
    formulas = NoteFormulaSerializer(many=True, max_length=20)
    comparison = ComparisonSerializer(required=False)
    diagram = NoteGraphSerializer(required=False)
    mind_map = NoteGraphSerializer(required=False)


class NoteSerializer(serializers.ModelSerializer):
    language = serializers.ChoiceField(choices=LANGUAGES, read_only=True)
    class Meta:
        model = Note
        read_only_fields = fields = [field.name for field in Note._meta.fields if field.name != 'owner']


class NoteGenerationSerializer(serializers.ModelSerializer):
    note = NoteSerializer(read_only=True, allow_null=True)
    deleted = serializers.SerializerMethodField()

    class Meta:
        model = NoteGeneration
        fields = ['request_id', 'state', 'note', 'deleted', 'error_code', 'steps_completed', 'deadline', 'created_at', 'updated_at']
        read_only_fields = fields

    def get_deleted(self, obj) -> bool:
        return obj.state == 'completed' and not obj.note_id


class NotesCapabilitiesSerializer(serializers.Serializer):
    generation_available = serializers.BooleanField()
    transcription_available = serializers.BooleanField()
    max_source_chars = serializers.IntegerField()
    max_sources = serializers.IntegerField()
    audio_max_bytes = serializers.IntegerField()
    styles = serializers.ListField(child=serializers.CharField())
    languages = serializers.ListField(child=serializers.CharField())
