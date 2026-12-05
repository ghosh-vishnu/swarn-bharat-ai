import asyncio

from asgiref.sync import async_to_sync
from django.db import transaction
from drf_spectacular.utils import extend_schema
from rest_framework import viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response

from common.permissions import IsAcademyAdmin
from reporting.services import audit
from skills.graph import lock_catalogue

from . import serializers as s
from .adapters import ProviderError, get_adapter, normalize_error
from .models import ModelConfig, Provider, TaskRoute


class ConfigurationViewSet(viewsets.ModelViewSet):
    permission_classes = [IsAcademyAdmin]
    http_method_names = ["get", "post", "patch", "delete", "head", "options"]

    @transaction.atomic
    def perform_create(self, serializer):
        lock_catalogue(self.request.user)
        audit(self.request.user, "ai_configuration.create", serializer.save())

    @transaction.atomic
    def perform_update(self, serializer):
        lock_catalogue(self.request.user)
        audit(self.request.user, "ai_configuration.update", serializer.save())

    @transaction.atomic
    def perform_destroy(self, instance):
        lock_catalogue(self.request.user)
        instance.is_active = False
        instance.save(update_fields=["is_active", "updated_at"])
        audit(self.request.user, "ai_configuration.deactivate", instance)


class ProviderViewSet(ConfigurationViewSet):
    serializer_class = s.ProviderSerializer
    queryset = Provider.objects.order_by("code")

    def perform_update(self, serializer):
        if (
            "code" in serializer.validated_data
            and serializer.validated_data["code"] != serializer.instance.code
        ):
            raise ValidationError("Provider identity is immutable.")
        super().perform_update(serializer)


class ModelViewSet(ConfigurationViewSet):
    serializer_class = s.ModelSerializer
    queryset = ModelConfig.objects.select_related("provider").order_by("name", "id")

    @extend_schema(request=None, responses=s.AvailabilitySerializer)
    @action(detail=True, methods=["post"])
    def availability(self, request, pk=None):
        model = self.get_object()

        async def check():
            async with asyncio.timeout(model.timeout_seconds):
                return await get_adapter(model).available()

        try:
            available = async_to_sync(check)()
            return Response({"available": available, "error_code": ""})
        except Exception as exc:  # noqa: BLE001 - Normalize provider exceptions without returning secrets.
            error = exc if isinstance(exc, ProviderError) else normalize_error(exc)
            return Response({"available": False, "error_code": error.code})


class RouteViewSet(ConfigurationViewSet):
    serializer_class = s.RouteSerializer
    queryset = TaskRoute.objects.select_related("model__provider").order_by(
        "task", "priority"
    )
