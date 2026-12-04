from django.db.models import Count, Sum
from django.shortcuts import get_object_or_404
from django.utils import timezone
from drf_spectacular.utils import extend_schema
from rest_framework import serializers, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from common.permissions import IsAcademyAdmin

from .analytics import progress
from .models import AuditEvent, LearningPolicy, Notification
from .services import audit


class AuditSerializer(serializers.ModelSerializer):
    class Meta:
        model = AuditEvent
        fields = "__all__"


class AuditViewSet(viewsets.ReadOnlyModelViewSet):
    permission_classes = [IsAcademyAdmin]
    serializer_class = AuditSerializer

    def get_queryset(self):
        qs = AuditEvent.objects.all()
        for param in ["action", "actor_id", "object_type", "object_id"]:
            if self.request.query_params.get(param):
                qs = qs.filter(**{param: self.request.query_params[param]})
        return qs


class PolicySerializer(serializers.ModelSerializer):
    class Meta:
        model = LearningPolicy
        fields = "__all__"

    def validate(self, attrs):
        for key, low, high in [
            ("minimum_answers", 1, 10000),
            ("weak_accuracy_percent", 0, 100),
            ("recommendation_limit", 1, 20),
        ]:
            value = attrs.get(key, getattr(self.instance, key, 1))
            if not low <= value <= high:
                raise serializers.ValidationError({key: "Outside allowed limits."})
        if attrs.get("name", "default") != "default":
            raise serializers.ValidationError(
                "Only the default learning policy is supported."
            )
        return attrs


class PolicyViewSet(viewsets.ModelViewSet):
    permission_classes = [IsAcademyAdmin]
    serializer_class = PolicySerializer
    queryset = LearningPolicy.objects.all()
    http_method_names = ["get", "post", "patch", "head", "options"]

    def perform_create(self, serializer):
        policy = serializer.save()
        audit(self.request.user, "policy.create", policy)

    def perform_update(self, serializer):
        policy = serializer.save()
        audit(self.request.user, "policy.update", policy)


class ProgressResponseSerializer(serializers.Serializer):
    outcomes = serializers.DictField()
    attempted_questions = serializers.IntegerField()
    correct = serializers.IntegerField()
    incorrect = serializers.IntegerField()
    unanswered = serializers.IntegerField()
    accuracy_percent = serializers.FloatField(allow_null=True)
    assessment_attempts = serializers.IntegerField()
    topics = serializers.ListField(child=serializers.DictField())
    subjects = serializers.ListField(child=serializers.DictField())
    trends = serializers.ListField(child=serializers.DictField())
    weak_topics = serializers.ListField(child=serializers.DictField())
    recommendations = serializers.ListField(child=serializers.DictField())
    learning = serializers.DictField()


class DashboardResponseSerializer(serializers.Serializer):
    profile = serializers.DictField()
    progress = ProgressResponseSerializer()
    conversations = serializers.ListField(child=serializers.DictField())
    documents = serializers.ListField(child=serializers.DictField())
    recent_assessments = serializers.ListField(child=serializers.DictField())
    revision_items = serializers.ListField(child=serializers.DictField())
    subscription = serializers.DictField()
    continue_learning = serializers.ListField(child=serializers.DictField())
    recent_subjects = serializers.ListField(child=serializers.DictField())
    running_assessments = serializers.ListField(child=serializers.DictField())
    upcoming_events = serializers.ListField(child=serializers.DictField())
    upcoming_tests = serializers.ListField(child=serializers.DictField())
    study_goals = serializers.ListField(child=serializers.DictField())
    recommended_topics = serializers.ListField(child=serializers.DictField())
    notifications = serializers.ListField(child=serializers.DictField())
    unread_notifications = serializers.IntegerField()
    generated_at = serializers.DateTimeField()
    insights = serializers.DictField()
    daily_recommendations = serializers.ListField(child=serializers.DictField())
    ai_personalization = serializers.DictField()


class DashboardQuerySerializer(serializers.Serializer):
    subject = serializers.UUIDField(required=False)


def selected_subject(request):
    from knowledge.models import Subject

    query = DashboardQuerySerializer(data=request.query_params)
    query.is_valid(raise_exception=True)
    subject_id = query.validated_data.get("subject")
    return (
        get_object_or_404(Subject, pk=subject_id, is_active=True)
        if subject_id
        else None
    )


class InsightsResponseSerializer(serializers.Serializer):
    date = serializers.DateField()
    subject_id = serializers.UUIDField(allow_null=True)
    profile_completeness = serializers.DictField()
    priorities = serializers.ListField(child=serializers.DictField())
    daily_recommendations = serializers.ListField(child=serializers.DictField())
    activity = serializers.DictField()
    performance = serializers.DictField()
    recommendation_method = serializers.CharField()


class InsightsView(APIView):
    serializer_class = InsightsResponseSerializer

    @extend_schema(parameters=[DashboardQuerySerializer])
    def get(self, request):
        from .insights import student_insights
        return Response(student_insights(request.user, selected_subject(request)))


class AdminDashboardResponseSerializer(serializers.Serializer):
    students = serializers.IntegerField()
    documents = serializers.ListField(child=serializers.DictField())
    assessments = serializers.ListField(child=serializers.DictField())
    subscriptions = serializers.ListField(child=serializers.DictField())
    ai_requests = serializers.ListField(child=serializers.DictField())
    costs = serializers.ListField(child=serializers.DictField())
    feedback_count = serializers.IntegerField()


class ProgressView(APIView):
    serializer_class = ProgressResponseSerializer

    @extend_schema(parameters=[DashboardQuerySerializer])
    def get(self, request):
        return Response(progress(request.user, subject=selected_subject(request)))


class DashboardView(APIView):
    serializer_class = DashboardResponseSerializer

    @extend_schema(parameters=[DashboardQuerySerializer])
    def get(self, request):
        from .dashboard import dashboard

        return Response(dashboard(request.user, subject=selected_subject(request)))


class NotificationSerializer(serializers.ModelSerializer):
    is_read = serializers.SerializerMethodField()

    class Meta:
        model = Notification
        fields = [
            "id",
            "kind",
            "title",
            "body",
            "action_url",
            "is_read",
            "read_at",
            "created_at",
        ]
        read_only_fields = fields

    def get_is_read(self, obj) -> bool:
        return obj.read_at is not None


class NotificationReadSerializer(serializers.Serializer):
    is_read = serializers.BooleanField(required=True)


class NotificationFilterSerializer(serializers.Serializer):
    unread = serializers.BooleanField(required=False)
    kind = serializers.ChoiceField(choices=Notification.Kind.choices, required=False)


class NotificationCountSerializer(serializers.Serializer):
    unread_count = serializers.IntegerField()


class NotificationMarkAllSerializer(serializers.Serializer):
    updated = serializers.IntegerField()


class NotificationViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = NotificationSerializer
    queryset = Notification.objects.none()
    http_method_names = ["get", "patch", "post", "head", "options"]

    def get_queryset(self):
        from .notifications import visible_notifications

        qs = visible_notifications(self.request.user)
        # Read actions must not inherit list filters (e.g. unread=true).
        if self.action == "list":
            query = NotificationFilterSerializer(data=self.request.query_params)
            query.is_valid(raise_exception=True)
            if "unread" in self.request.query_params:
                qs = qs.filter(read_at__isnull=query.validated_data["unread"])
            if "kind" in query.validated_data:
                qs = qs.filter(kind=query.validated_data["kind"])
        return qs

    @extend_schema(parameters=[NotificationFilterSerializer])
    def list(self, request, *args, **kwargs):
        return super().list(request, *args, **kwargs)

    @extend_schema(request=NotificationReadSerializer, responses=NotificationSerializer)
    def partial_update(self, request, *args, **kwargs):
        notification = self.get_object()
        if "is_read" not in request.data:
            raise ValidationError({"is_read": "This field is required."})
        serializer = NotificationReadSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        # Conditional updates preserve the original read timestamp on retries.
        if serializer.validated_data["is_read"]:
            Notification.objects.filter(
                pk=notification.pk, read_at__isnull=True
            ).update(read_at=timezone.now())
        else:
            Notification.objects.filter(pk=notification.pk).update(read_at=None)
        notification.refresh_from_db()
        return Response(NotificationSerializer(notification).data)

    @extend_schema(responses=NotificationCountSerializer)
    @action(detail=False, methods=["get"], url_path="unread-count")
    def unread_count(self, request):
        return Response(
            {"unread_count": self.get_queryset().filter(read_at__isnull=True).count()}
        )

    @extend_schema(request=None, responses=NotificationMarkAllSerializer)
    @action(detail=False, methods=["post"], url_path="mark-all-read")
    def mark_all_read(self, request):
        # PostgreSQL cannot update through nullable reminder joins; use a subquery.
        ids = self.get_queryset().filter(read_at__isnull=True).values("pk")
        updated = Notification.objects.filter(pk__in=ids, owner=request.user).update(
            read_at=timezone.now()
        )
        return Response({"updated": updated})


class AdminDashboardView(APIView):
    permission_classes = [IsAcademyAdmin]
    serializer_class = AdminDashboardResponseSerializer

    def get(self, request):
        from accounts.models import User
        from ai_tutor.models import AnswerFeedback
        from assessments.models import Attempt
        from documents.models import Document
        from subscriptions.models import Subscription
        from usage.models import UsageAttempt

        return Response(
            {
                "students": User.objects.filter(is_staff=False).count(),
                "documents": list(
                    Document.objects.values("state").annotate(count=Count("id"))
                ),
                "assessments": list(
                    Attempt.objects.values("state").annotate(count=Count("id"))
                ),
                "subscriptions": list(
                    Subscription.objects.values("status").annotate(count=Count("id"))
                ),
                "ai_requests": list(
                    UsageAttempt.objects.values("status").annotate(count=Count("id"))
                ),
                "costs": list(
                    UsageAttempt.objects.exclude(estimated_cost=None)
                    .values("currency")
                    .annotate(total=Sum("estimated_cost"))
                ),
                "feedback_count": AnswerFeedback.objects.count(),
            }
        )
