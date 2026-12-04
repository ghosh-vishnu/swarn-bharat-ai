import hashlib
import json
from datetime import UTC, timedelta

from django.db import transaction
from django.utils import timezone
from drf_spectacular.utils import extend_schema
from rest_framework import serializers, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response

from ai_tutor.services import Conflict
from coursework.services import lock_user
from reporting.services import audit

from .models import AcademicEvent, ProductivityGoal, StudySession


class SessionSerializer(serializers.ModelSerializer):
    class Meta:
        model = StudySession
        exclude = ["owner", "payload_hash"]
        read_only_fields = ["id", "duration_seconds", "created_at", "updated_at"]

    def validate(self, attrs):
        start, end = attrs["starts_at"], attrs["ends_at"]
        if (
            (end - start).total_seconds() < 1
            or end > timezone.now()
            or end - start > timedelta(hours=12)
        ):
            raise ValidationError(
                "Record a completed session lasting at most 12 hours, without future time."
            )
        if len(attrs.get("notes", "")) > 5000:
            raise ValidationError({"notes": "Maximum 5000 characters."})
        subject, topic = attrs.get("subject"), attrs.get("topic")
        from knowledge.models import visible_topic_ids

        if subject and not subject.is_active:
            raise ValidationError({"subject": "Subject unavailable."})
        if topic:
            if topic.pk not in visible_topic_ids() or (
                subject and topic.subject_id != subject.pk
            ):
                raise ValidationError(
                    {"topic": "Topic unavailable or does not match subject."}
                )
            attrs["subject"] = topic.subject
        event = attrs.get("event")
        if event and (
            event.owner_id != self.context["request"].user.pk
            or event.kind != "study_session"
        ):
            raise ValidationError({"event": "Select your own study session event."})
        if event:
            selected_subject = attrs.get("subject")
            if (
                event.subject_id
                and selected_subject
                and selected_subject.pk != event.subject_id
            ):
                raise ValidationError(
                    {"event": "Calendar event belongs to a different subject."}
                )
            if event.topic_id and topic and topic.pk != event.topic_id:
                raise ValidationError(
                    {"event": "Calendar event belongs to a different topic."}
                )
        return attrs

    def get_fields(self):
        fields = super().get_fields()
        request = self.context.get("request")
        fields["event"].queryset = (
            AcademicEvent.objects.filter(owner=request.user)
            if request and request.user.is_authenticated
            else AcademicEvent.objects.none()
        )
        return fields


class ProductivitySummarySerializer(serializers.Serializer):
    timezone = serializers.CharField()
    measurement = serializers.CharField()
    today_seconds = serializers.IntegerField()
    week_seconds = serializers.IntegerField()
    days = serializers.ListField(child=serializers.DictField())
    active_days_30 = serializers.IntegerField()
    streak_days = serializers.IntegerField()
    streak_window_days = serializers.IntegerField()
    goals = serializers.ListField(child=serializers.DictField())
    goals_scope = serializers.CharField()
    limitations = serializers.ListField(child=serializers.CharField())


class SessionViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = SessionSerializer
    queryset = StudySession.objects.none()

    def get_queryset(self):
        qs = StudySession.objects.filter(owner=self.request.user)
        for key in ["subject", "topic"]:
            if key in self.request.query_params:
                qs = qs.filter(
                    **{
                        key: serializers.UUIDField().run_validation(
                            self.request.query_params[key]
                        )
                    }
                )
        for key, lookup in [("from", "starts_at__gte"), ("to", "starts_at__lt")]:
            if key in self.request.query_params:
                qs = qs.filter(
                    **{
                        lookup: serializers.DateTimeField().run_validation(
                            self.request.query_params[key]
                        )
                    }
                )
        return qs

    @transaction.atomic
    def create(self, request):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        signature = hashlib.sha256(
            json.dumps(data, default=str, sort_keys=True).encode()
        ).hexdigest()
        lock_user(request.user)
        old = StudySession.objects.filter(
            owner=request.user, request_id=data["request_id"]
        ).first()
        if old:
            if old.payload_hash != signature:
                raise Conflict("Session request key was used with different data.")
            return Response(self.get_serializer(old).data)
        if StudySession.objects.filter(
            owner=request.user,
            starts_at__lt=data["ends_at"],
            ends_at__gt=data["starts_at"],
        ).exists():
            raise Conflict("Study sessions cannot overlap.")
        row = serializer.save(
            owner=request.user,
            payload_hash=signature,
            duration_seconds=int((data["ends_at"] - data["starts_at"]).total_seconds()),
        )
        audit(request.user, "study_session.record", row)
        return Response(self.get_serializer(row).data, status=201)

    @extend_schema(responses=ProductivitySummarySerializer)
    @action(detail=False, methods=["get"])
    def summary(self, request):
        from reporting.views import selected_subject

        return Response(productivity(request.user, selected_subject(request)))


class GoalSerializer(serializers.ModelSerializer):
    target_minutes = serializers.IntegerField(min_value=1, max_value=5040)

    class Meta:
        model = ProductivityGoal
        exclude = ["owner"]
        read_only_fields = ["id", "created_at", "updated_at"]

    def validate(self, attrs):
        start = attrs.get("starts_on", getattr(self.instance, "starts_on", None))
        period = attrs.get("period", getattr(self.instance, "period", None))
        target = attrs.get(
            "target_minutes", getattr(self.instance, "target_minutes", 1)
        )
        if period == "daily" and target > 720:
            raise ValidationError({"target_minutes": "Daily maximum is 720 minutes."})
        if period == "weekly" and start.weekday() != 0:
            raise ValidationError({"starts_on": "Weekly goals start on Monday."})
        return attrs


class GoalViewSet(viewsets.ModelViewSet):
    serializer_class = GoalSerializer
    queryset = ProductivityGoal.objects.none()
    http_method_names = ["get", "post", "patch", "delete", "head", "options"]

    def get_queryset(self):
        return ProductivityGoal.objects.filter(owner=self.request.user)

    @transaction.atomic
    def perform_create(self, serializer):
        lock_user(self.request.user)
        if (
            self.get_queryset()
            .filter(
                period=serializer.validated_data["period"],
                starts_on=serializer.validated_data["starts_on"],
            )
            .exists()
        ):
            raise Conflict("A goal already exists for this period.")
        serializer.save(owner=self.request.user)

    @transaction.atomic
    def perform_update(self, serializer):
        lock_user(self.request.user)
        serializer.instance = (
            self.get_queryset().select_for_update().get(pk=serializer.instance.pk)
        )
        data = serializer.validate(serializer.validated_data)
        if (
            self.get_queryset()
            .exclude(pk=serializer.instance.pk)
            .filter(
                period=data.get("period", serializer.instance.period),
                starts_on=data.get("starts_on", serializer.instance.starts_on),
            )
            .exists()
        ):
            raise Conflict("A goal already exists for this period.")
        serializer.save()


def productivity(user, subject=None):
    from zoneinfo import ZoneInfo

    zone = ZoneInfo(timezone.get_current_timezone_name())
    now = timezone.now()
    today = now.astimezone(zone).date()
    start_day = today - timedelta(days=29)
    sessions = StudySession.objects.filter(
        owner=user,
        ends_at__gt=timezone.datetime.combine(
            start_day, timezone.datetime.min.time(), tzinfo=zone
        ),
    )
    if subject:
        sessions = sessions.filter(subject=subject)
    days = {}
    # Split sessions at local midnight; never count an interval twice.
    for row in sessions.iterator():
        cursor, end = (
            row.starts_at.astimezone(zone),
            min(row.ends_at, now).astimezone(zone),
        )
        while cursor < end:
            boundary = timezone.datetime.combine(
                cursor.date() + timedelta(days=1),
                timezone.datetime.min.time(),
                tzinfo=zone,
            )
            finish = min(end, boundary)
            day = cursor.date()
            if day >= start_day:
                days[day] = days.get(day, 0) + int(
                    (finish.astimezone(UTC) - cursor.astimezone(UTC)).total_seconds()
                )
            cursor = finish
    week = today - timedelta(days=today.weekday())
    goals = []
    goal_rows = ProductivityGoal.objects.filter(
        owner=user, starts_on__gte=start_day, starts_on__lte=today
    )
    # Goals apply across subjects; do not grade global goals against filtered time.
    if subject:
        goal_rows = goal_rows.none()
    for row in goal_rows:
        last = row.starts_on + timedelta(days=1 if row.period == "daily" else 7)
        seconds = sum(
            value for day, value in days.items() if row.starts_on <= day < last
        )
        goals.append(
            {
                "id": str(row.pk),
                "period": row.period,
                "starts_on": row.starts_on,
                "target_minutes": row.target_minutes,
                "tracked_seconds": seconds,
                "achieved": seconds >= row.target_minutes * 60,
            }
        )
    streak = 0
    cursor = today if days.get(today) else today - timedelta(days=1)
    while days.get(cursor) and cursor >= start_day:
        streak += 1
        cursor -= timedelta(days=1)
    return {
        "timezone": str(zone),
        "measurement": "student_reported_completed_sessions",
        "today_seconds": days.get(today, 0),
        "week_seconds": sum(value for day, value in days.items() if day >= week),
        "days": [
            {"date": day, "seconds": value} for day, value in sorted(days.items())
        ],
        "active_days_30": len(days),
        "streak_days": streak,
        "streak_window_days": 30,
        "goals": goals,
        "goals_scope": "all_subjects" if not subject else "omitted_for_subject_filter",
        "limitations": [
            "Study duration does not establish skill proficiency.",
            "No automatic device activity monitoring.",
        ],
    }
