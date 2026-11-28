from django.conf import settings
from django.db.models import Count, Sum
from django.utils import timezone
from drf_spectacular.utils import extend_schema
from rest_framework import generics, serializers
from rest_framework.response import Response
from rest_framework.views import APIView

from common.permissions import IsAcademyAdmin
from common.views import uuid_filter

from .models import UsageAttempt, UsageWindow


class AttemptSerializer(serializers.ModelSerializer):
    class Meta:
        model = UsageAttempt
        fields = [
            "id",
            "request_id",
            "feature",
            "provider_code",
            "model_name",
            "prompt_version_id",
            "status",
            "input_tokens",
            "output_tokens",
            "currency",
            "estimated_cost",
            "latency_ms",
            "error_code",
            "created_at",
        ]


class CostSummarySerializer(serializers.Serializer):
    currency = serializers.CharField()
    estimated_cost = serializers.DecimalField(max_digits=20, decimal_places=10)
    attempts = serializers.IntegerField()


class UsageSummarySerializer(serializers.Serializer):
    day = serializers.DateField()
    daily_request_limit = serializers.IntegerField()
    requests_used = serializers.IntegerField()
    requests_remaining = serializers.IntegerField()
    successful_requests = serializers.IntegerField()
    failed_requests = serializers.IntegerField()
    costs_by_currency = CostSummarySerializer(many=True)
    unknown_cost_attempts = serializers.IntegerField()
    limit_policy = serializers.CharField()
    cost_period = serializers.CharField()


class UsageView(APIView):
    @extend_schema(responses=UsageSummarySerializer)
    def get(self, request):
        from ai_tutor.services import recover_expired

        recover_expired(request.user)
        day = timezone.now().date()
        window = UsageWindow.objects.filter(user=request.user, day=day).first()
        attempts = UsageAttempt.objects.filter(user=request.user)
        used = window.reserved_requests if window else 0
        return Response(
            {
                "day": day,
                "daily_request_limit": settings.AI_DAILY_REQUEST_LIMIT,
                "requests_used": used,
                "requests_remaining": max(0, settings.AI_DAILY_REQUEST_LIMIT - used),
                "successful_requests": window.successful_requests if window else 0,
                "failed_requests": window.failed_requests if window else 0,
                "costs_by_currency": CostSummarySerializer(
                    attempts.exclude(estimated_cost=None)
                    .values("currency")
                    .annotate(
                        estimated_cost=Sum("estimated_cost"), attempts=Count("id")
                    )
                    .order_by("currency"),
                    many=True,
                ).data,
                "unknown_cost_attempts": attempts.filter(estimated_cost=None).count(),
                "limit_policy": "UTC daily safety limit counts accepted requests, including failures; this is not a billing credit balance.",
                "cost_period": "all_time",
            }
        )


class AttemptListView(generics.ListAPIView):
    serializer_class = AttemptSerializer

    def get_queryset(self):
        return UsageAttempt.objects.filter(user=self.request.user)


class AdminAttemptSerializer(AttemptSerializer):
    class Meta(AttemptSerializer.Meta):
        fields = AttemptSerializer.Meta.fields + ["user"]
        read_only_fields = fields


class AdminAttemptListView(generics.ListAPIView):
    permission_classes = [IsAcademyAdmin]
    serializer_class = AdminAttemptSerializer

    def get_queryset(self):
        return uuid_filter(
            UsageAttempt.objects.all(),
            self.request.query_params,
            {"user": "user_id", "request_id": "request_id"},
        )
