from string import Template

from rest_framework import serializers

from .models import PromptTemplate, PromptTestResult, PromptVersion


class TemplateSerializer(serializers.ModelSerializer):
    class Meta:
        model = PromptTemplate
        fields = ["id", "task", "name", "is_active", "active_version"]
        read_only_fields = ["active_version"]


class PromptVersionSerializer(serializers.ModelSerializer):
    instructions = serializers.CharField(max_length=16000, trim_whitespace=False)
    variables = serializers.ListField(
        child=serializers.RegexField(r"^[a-z][a-z0-9_]{0,40}$"), max_length=30
    )

    class Meta:
        model = PromptVersion
        fields = [
            "id",
            "template",
            "number",
            "status",
            "author",
            "reviewer",
            "review_note",
            "published_at",
            "instructions",
            "variables",
            "tested_at",
            "tested_fingerprint",
            "test_request_id",
        ]
        read_only_fields = [
            "number",
            "status",
            "author",
            "reviewer",
            "review_note",
            "published_at",
            "tested_at",
            "tested_fingerprint",
            "test_request_id",
        ]

    def validate(self, attrs):
        template = attrs.get("template") or self.instance.template
        instructions = attrs.get(
            "instructions", getattr(self.instance, "instructions", "")
        )
        variables = attrs.get("variables", getattr(self.instance, "variables", []))
        parsed = Template(instructions)
        if (
            not parsed.is_valid()
            or set(parsed.get_identifiers()) != set(variables)
            or len(variables) != len(set(variables))
        ):
            raise serializers.ValidationError(
                "Declared variables must match the $variable placeholders exactly; use $$ for literal dollar signs."
            )
        if template.task in ("tutor", "knowledge") and set(variables) != {
            "level",
            "language",
            "context",
        }:
            raise serializers.ValidationError(
                "Tutor/knowledge prompts require exactly level, language and context variables."
            )
        return attrs


class PromptTestSerializer(serializers.Serializer):
    variables = serializers.DictField(
        child=serializers.CharField(max_length=20000, allow_blank=True)
    )
    question = serializers.CharField(max_length=12000)


class PromptTestResultSerializer(serializers.Serializer):
    request_id = serializers.UUIDField()
    answer = serializers.CharField()
    tested_at = serializers.DateTimeField()


class PromptTestHistorySerializer(serializers.ModelSerializer):
    class Meta:
        model = PromptTestResult
        fields = [
            "id",
            "version",
            "tester",
            "request_id",
            "fingerprint",
            "variables",
            "question",
            "answer",
            "created_at",
        ]
        read_only_fields = fields
