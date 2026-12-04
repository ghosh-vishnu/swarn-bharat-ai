import math

from django.conf import settings
from rest_framework import serializers

from .models import ModelConfig, Provider, TaskRoute


class ProviderSerializer(serializers.ModelSerializer):
    credential_configured = serializers.SerializerMethodField()

    class Meta:
        model = Provider
        fields = ["id", "code", "is_active", "credential_configured"]

    def get_credential_configured(self, obj) -> bool:
        return bool(settings.AI_PROVIDER_KEYS.get(obj.code))


class ModelSerializer(serializers.ModelSerializer):
    class Meta:
        model = ModelConfig
        fields = [
            "id",
            "provider",
            "name",
            "model_id",
            "is_active",
            "supports_streaming",
            'supports_vision',
            "parameters",
            "timeout_seconds",
            "max_retries",
            "max_output_tokens",
            "max_context_chars",
            "input_cost_per_million",
            "output_cost_per_million",
            "currency",
        ]

    def validate(self, attrs):
        parameters = attrs.get("parameters", getattr(self.instance, "parameters", {}))
        if not isinstance(parameters, dict) or set(parameters) - {
            "temperature",
            "top_p",
        }:
            raise serializers.ValidationError(
                {
                    "parameters": "Supported optional parameters are temperature and top_p."
                }
            )
        for key, value in parameters.items():
            maximum = 2 if key == "temperature" else 1
            if (
                isinstance(value, bool)
                or not isinstance(value, (float, int))
                or not math.isfinite(value)
                or not 0 <= value <= maximum
            ):
                raise serializers.ValidationError(
                    {
                        "parameters": "Temperature must be between 0–2; top_p between 0–1."
                    }
                )
        provider = attrs.get("provider") or getattr(self.instance, "provider", None)
        if (
            provider
            and provider.code == "anthropic"
            and parameters.get("temperature", 0) > 1
        ):
            raise serializers.ValidationError(
                {"parameters": "Anthropic temperature must be between 0–1."}
            )
        if provider and provider.code == "anthropic" and len(parameters) > 1:
            raise serializers.ValidationError(
                {
                    "parameters": "For Anthropic configure temperature or top_p, not both."
                }
            )
        currency = attrs.get("currency", getattr(self.instance, "currency", ""))
        rates = [
            attrs.get(field, getattr(self.instance, field, None))
            for field in ("input_cost_per_million", "output_cost_per_million")
        ]
        if any(rate is not None for rate in rates) and (
            not all(rate is not None for rate in rates)
            or len(currency) != 3
            or not currency.isalpha()
        ):
            raise serializers.ValidationError(
                "Configure both prices and a three-letter currency, or leave pricing unknown."
            )
        if currency:
            attrs["currency"] = currency.upper()
        return attrs


class RouteSerializer(serializers.ModelSerializer):
    class Meta:
        model = TaskRoute
        fields = ["id", "task", "model", "priority", "is_active"]


class AvailabilitySerializer(serializers.Serializer):
    available = serializers.BooleanField()
    error_code = serializers.CharField(allow_blank=True)
