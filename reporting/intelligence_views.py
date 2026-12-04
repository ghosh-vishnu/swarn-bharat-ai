from django.shortcuts import get_object_or_404
from django.utils import timezone
from drf_spectacular.utils import extend_schema
from rest_framework import generics, serializers
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from common.generation import GenerationUnavailable, prepare
from knowledge.models import Subject

from .intelligence import cached_report, generate_analysis, recover_reports, snapshot
from .models import IntelligenceReport
from .views import DashboardQuerySerializer, selected_subject


class AnalysisRequestSerializer(serializers.Serializer):
    request_id = serializers.UUIDField()
    subject = serializers.UUIDField(required=False)


class IntelligenceReportSerializer(serializers.ModelSerializer):
    is_current = serializers.SerializerMethodField()

    class Meta:
        model = IntelligenceReport
        fields = [
            "id",
            "request_id",
            "kind",
            "subject",
            "state",
            "result",
            "error_code",
            "valid_on",
            "is_current",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields

    def get_is_current(self, obj) -> bool:
        return (
            obj.state == "completed"
            and obj.valid_on == timezone.localdate()
            and obj.input_hash == snapshot(obj.owner, obj.kind, obj.subject)[0]
        )


class AnalysisAvailabilitySerializer(serializers.Serializer):
    available = serializers.BooleanField()
    configuration_ready = serializers.BooleanField()
    report = IntelligenceReportSerializer(allow_null=True)
    detail = serializers.CharField()


class AnalysisView(APIView):
    kind = "profile"
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "ai"

    @extend_schema(
        parameters=[DashboardQuerySerializer], responses=AnalysisAvailabilitySerializer
    )
    def get(self, request):
        from django.conf import settings

        subject = selected_subject(request)
        report = cached_report(request.user, self.kind, subject)
        configured = False
        try:
            _, routes, _ = prepare(
                "profile" if self.kind == "profile" else "recommendation",
                {"context": "{}", "language": "en", "level": "beginner"},
            )
            configured = any(
                settings.AI_PROVIDER_KEYS.get(route.model.provider.code)
                for route in routes
            )
        except GenerationUnavailable:
            pass
        return Response(
            {
                "available": report is not None,
                "configuration_ready": configured,
                "report": IntelligenceReportSerializer(report).data if report else None,
                "detail": "Current cached AI analysis."
                if report
                else "No current analysis. POST a request_id after configuring a reviewed prompt, model route and provider key.",
            }
        )

    @extend_schema(
        request=AnalysisRequestSerializer, responses=IntelligenceReportSerializer
    )
    def post(self, request):
        serializer = AnalysisRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        subject = (
            get_object_or_404(Subject, pk=data["subject"], is_active=True)
            if data.get("subject")
            else None
        )
        report = generate_analysis(request.user, self.kind, data["request_id"], subject)
        return Response(IntelligenceReportSerializer(report).data)


class IntelligenceStatusView(generics.RetrieveAPIView):
    serializer_class = IntelligenceReportSerializer
    lookup_field = "request_id"

    def get_queryset(self):
        recover_reports(self.request.user)
        return IntelligenceReport.objects.filter(owner=self.request.user)
