from django.utils import timezone
from rest_framework import serializers

from .models import (
    CareerCategory,
    CareerInterest,
    CareerRole,
    Industry,
    IndustrySkill,
    IndustryTrend,
    RoleSkillMapping,
)


class CatalogueSerializer(serializers.ModelSerializer):
    expected_updated_at = serializers.DateTimeField(required=False, write_only=True)

    def validate(self, attrs):
        expected = attrs.get("expected_updated_at")
        if self.instance and expected and self.instance.updated_at != expected:
            from ai_tutor.services import Conflict

            raise Conflict("Catalogue entry changed; reload before editing.")
        for field in self.Meta.model._meta.fields:
            if (
                field.name in attrs
                and field.get_internal_type() == "TextField"
                and len(attrs[field.name]) > 20000
            ):
                raise serializers.ValidationError(
                    {field.name: "Maximum 20000 characters."}
                )
        return attrs

    def create(self, validated_data):
        validated_data.pop("expected_updated_at", None)
        return super().create(validated_data)

    def update(self, instance, validated_data):
        validated_data.pop("expected_updated_at", None)
        return super().update(instance, validated_data)

    class Meta:
        fields = "__all__"
        read_only_fields = ["id", "created_at", "updated_at"]


class CategorySerializer(CatalogueSerializer):
    class Meta(CatalogueSerializer.Meta):
        model = CareerCategory


class IndustrySerializer(CatalogueSerializer):
    class Meta(CatalogueSerializer.Meta):
        model = Industry


class SkillSerializer(CatalogueSerializer):
    def validate(self, attrs):
        attrs = super().validate(attrs)
        if self.instance and attrs.get('dimension', self.instance.dimension) != self.instance.dimension and self.instance.skill_questions.exclude(assessment__status='draft').exists():
            raise serializers.ValidationError({'dimension': 'This skill is used by reviewed assessments. Create a new skill instead of changing its dimension.'})
        return attrs

    class Meta(CatalogueSerializer.Meta):
        model = IndustrySkill


class RoleSerializer(CatalogueSerializer):
    class Meta(CatalogueSerializer.Meta):
        model = CareerRole

    def validate(self, attrs):
        attrs = super().validate(attrs)
        if attrs.get("is_active", getattr(self.instance, "is_active", False)):
            for key in ["industry", "category"]:
                parent = attrs.get(key, getattr(self.instance, key, None))
                if not parent or not parent.is_active:
                    raise serializers.ValidationError(
                        {key: "Publish the parent catalogue first."}
                    )
            for key in ["description", "responsibilities", "education_requirements"]:
                if not attrs.get(key, getattr(self.instance, key, "")).strip():
                    raise serializers.ValidationError(
                        {key: "Required for a published career role."}
                    )
            if (
                not self.instance
                or not self.instance.skill_mappings.filter(
                    skill__is_active=True
                ).exists()
            ):
                raise serializers.ValidationError(
                    {
                        "is_active": "Create a draft role and map active skills before publishing."
                    }
                )
        return attrs


class MappingSerializer(CatalogueSerializer):
    importance = serializers.IntegerField(min_value=1, max_value=5, required=False)

    class Meta(CatalogueSerializer.Meta):
        model = RoleSkillMapping


class RoleSkillSerializer(MappingSerializer):
    skill_name = serializers.CharField(source="skill.name", read_only=True)
    skill_kind = serializers.CharField(source="skill.kind", read_only=True)


class TrendSerializer(CatalogueSerializer):
    class Meta(CatalogueSerializer.Meta):
        model = IndustryTrend

    def validate_source_url(self, value):
        from urllib.parse import urlsplit

        parsed = urlsplit(value)
        if parsed.scheme not in ["http", "https"] or parsed.username or parsed.password:
            raise serializers.ValidationError(
                "Use an HTTP(S) source URL without embedded credentials."
            )
        return value

    def validate(self, attrs):
        attrs = super().validate(attrs)
        value = lambda key: attrs.get(key, getattr(self.instance, key, None))
        if value("observed_on") > timezone.localdate() or value("expires_on") < value(
            "observed_on"
        ):
            raise serializers.ValidationError("Invalid observation/expiry dates.")
        if value("role") and value("role").industry_id != value("industry").pk:
            raise serializers.ValidationError(
                {"role": "Role belongs to a different industry."}
            )
        if value("is_active") and (
            not value("industry").is_active
            or (value("role") and not value("role").is_active)
            or (value("skill") and not value("skill").is_active)
        ):
            raise serializers.ValidationError(
                "Only active catalogue items may have published trends."
            )
        return attrs


class InterestSerializer(serializers.ModelSerializer):
    role = serializers.PrimaryKeyRelatedField(
        queryset=CareerRole.objects.filter(
            is_active=True, category__is_active=True, industry__is_active=True
        )
    )

    class Meta:
        model = CareerInterest
        fields = ["id", "role", "created_at"]
        read_only_fields = ["id", "created_at"]
