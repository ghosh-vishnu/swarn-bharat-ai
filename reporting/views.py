from django.db.models import Count, Sum
from rest_framework import serializers, viewsets
from rest_framework.response import Response
from rest_framework.views import APIView

from common.permissions import IsAcademyAdmin

from .analytics import progress
from .models import AuditEvent, LearningPolicy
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


class DashboardResponseSerializer(serializers.Serializer):
    profile = serializers.DictField()
    progress = ProgressResponseSerializer()
    conversations = serializers.ListField(child=serializers.DictField())
    documents = serializers.ListField(child=serializers.DictField())
    recent_assessments = serializers.ListField(child=serializers.DictField())
    revision_items = serializers.ListField(child=serializers.DictField())
    subscription = serializers.DictField()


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

    def get(self, request):
        return Response(progress(request.user))


class DashboardView(APIView):
    serializer_class = DashboardResponseSerializer

    def get(self, request):
        from ai_tutor.models import Conversation
        from assessments.models import Attempt
        from documents.models import Document
        from subscriptions.services import quota_summary
        from workspace.models import StudyItem

        user = request.user
        p = progress(user)
        return Response(
            {
                "profile": {"id": str(user.pk), "full_name": user.full_name},
                "progress": p,
                "conversations": list(
                    Conversation.objects.filter(owner=user)
                    .order_by("-updated_at")
                    .values("id", "title", "updated_at")[:5]
                ),
                "documents": list(
                    Document.objects.filter(owner=user)
                    .exclude(state="deleting")
                    .values("id", "name", "state")[:5]
                ),
                "recent_assessments": list(
                    Attempt.objects.filter(owner=user).values(
                        "id", "assessment__title", "state", "submitted_at"
                    )[:5]
                ),
                "revision_items": list(
                    StudyItem.objects.filter(
                        owner=user, kind="revision", completed=False
                    ).values("id", "title", "due_at")[:5]
                ),
                "subscription": quota_summary(user),
            }
        )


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
