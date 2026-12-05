import uuid
from datetime import timedelta

from django.conf import settings
from django.core.cache import cache
from django.db import connection
from django.db.models import Avg, Count, Sum
from django.utils import timezone
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema
from rest_framework import serializers, viewsets
from rest_framework.response import Response
from rest_framework.views import APIView

from common.permissions import IsAcademyAdmin
from usage.models import UsageAttempt

from .models import DatabaseBackup, OperationalAlert, SecurityEvent, WorkerHeartbeat


def service_health():
    services = {}
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
            services["database"] = cursor.fetchone()[0] == 1
    except Exception:  # noqa: BLE001 - Record sanitized integration failures; never expose provider credentials.
        services["database"] = False
    try:
        key = "health:" + uuid.uuid4().hex
        cache.set(key, "ok", timeout=15)
        services["cache"] = cache.get(key) == "ok"
        cache.delete(key)
    except Exception:  # noqa: BLE001 - Record sanitized integration failures; never expose provider credentials.
        services["cache"] = False
    heartbeat = (
        WorkerHeartbeat.objects.filter(key="celery").first()
        if services["database"]
        else None
    )
    services["worker"] = bool(
        heartbeat and heartbeat.last_seen_at > timezone.now() - timedelta(minutes=5)
    )
    return services


class HealthView(APIView):
    permission_classes = [IsAcademyAdmin]
    serializer_class = serializers.Serializer

    @extend_schema(responses=OpenApiTypes.OBJECT)
    def get(self, request):
        health = service_health()
        return Response(
            {
                "healthy": all(health.values()),
                "services": health,
                "configured": {
                    "payments": bool(
                        settings.RAZORPAY_KEY_ID
                        and settings.RAZORPAY_KEY_SECRET
                        and settings.RAZORPAY_WEBHOOK_SECRET
                    ),
                    "email_callbacks": bool(settings.EMAIL_CALLBACK_SECRET),
                    "operational_alerts": bool(
                        settings.OPS_WEBHOOK_URL and settings.OPS_WEBHOOK_SECRET
                    ),
                    "encrypted_backups": bool(
                        settings.BACKUPS_ENABLED and settings.BACKUP_ENCRYPTION_KEY
                    ),
                },
            },
            status=200 if all(health.values()) else 503,
            headers={"Cache-Control": "no-store"},
        )


class MetricQuerySerializer(serializers.Serializer):
    hours = serializers.IntegerField(min_value=1, max_value=168, default=24)


def metric_summary(hours=24):
    start = timezone.now() - timedelta(hours=hours)
    attempts = UsageAttempt.objects.filter(created_at__gte=start)
    from documents.models import Document
    from subscriptions.models import PurchaseOrder

    return {
        "window_hours": hours,
        "ai_attempts": list(attempts.values("status").annotate(count=Count("id"))),
        "models": list(
            attempts.values("provider_code", "model_name", "currency").annotate(
                attempts=Count("id"),
                average_latency_ms=Avg("latency_ms"),
                estimated_cost=Sum("estimated_cost"),
            )
        ),
        "security_events": list(
            SecurityEvent.objects.filter(created_at__gte=start)
            .values("kind")
            .annotate(occurrences=Sum("occurrences"))
        ),
        "documents": list(Document.objects.values("state").annotate(count=Count("id"))),
        "payment_orders": list(
            PurchaseOrder.objects.filter(created_at__gte=start)
            .values("state")
            .annotate(count=Count("id"))
        ),
        "latest_backup": DatabaseBackup.objects.filter(status="completed")
        .values("id", "completed_at", "verified_at")
        .first(),
    }


class MetricsView(APIView):
    permission_classes = [IsAcademyAdmin]
    serializer_class = MetricQuerySerializer

    @extend_schema(parameters=[MetricQuerySerializer], responses=OpenApiTypes.OBJECT)
    def get(self, request):
        s = MetricQuerySerializer(data=request.query_params)
        s.is_valid(raise_exception=True)
        return Response(
            metric_summary(s.validated_data["hours"]),
            headers={"Cache-Control": "no-store"},
        )


class SecurityEventSerializer(serializers.ModelSerializer):
    class Meta:
        model = SecurityEvent
        exclude = ["deduplication_key", "client_hash"]
        read_only_fields = [field.name for field in SecurityEvent._meta.fields]


class SecurityEventViewSet(viewsets.ReadOnlyModelViewSet):
    permission_classes = [IsAcademyAdmin]
    serializer_class = SecurityEventSerializer
    queryset = SecurityEvent.objects.all()


class AlertSerializer(serializers.ModelSerializer):
    class Meta:
        model = OperationalAlert
        fields = "__all__"
        read_only_fields = [field.name for field in OperationalAlert._meta.fields]


class AlertViewSet(viewsets.ReadOnlyModelViewSet):
    permission_classes = [IsAcademyAdmin]
    serializer_class = AlertSerializer
    queryset = OperationalAlert.objects.order_by("-created_at", "id")
