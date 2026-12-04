from datetime import timedelta

from django.db.models import Max
from django.utils import timezone

from accounts.serializers import UserSerializer
from ai_tutor.models import Conversation
from assessments.models import Attempt, PracticeAnswer
from documents.models import Document
from student_tools.models import AcademicEvent, StudyPlan
from subscriptions.services import quota_summary
from workspace.models import StudyItem

from .analytics import progress
from .insights import student_insights
from .notifications import visible_notifications


def dashboard(user, subject=None):
    now = timezone.now()
    conversations = Conversation.objects.filter(owner=user)
    events = AcademicEvent.objects.filter(owner=user, completed=False, ends_at__gt=now)
    plans = StudyPlan.objects.filter(owner=user, status="active")
    attempts = Attempt.objects.filter(owner=user)
    if subject:
        conversations = conversations.filter(subject=subject)
        events = events.filter(subject=subject)
        plans = plans.filter(subject=subject)
        # Assessment snapshots are immutable and carry the subject at submission.
        attempts = attempts.filter(
            questions__contains=[{"subject_id": str(subject.pk)}]
        )
    metrics = progress(user, subject=subject)
    learning = metrics["learning"]
    insights = student_insights(user, subject, metrics=metrics)
    from .intelligence import cached_report

    ai_report = cached_report(user, "dashboard", subject, insights)
    if ai_report:
        # Hard deadlines retain precedence even if an AI recommendation suggests another order.
        order = {
            key: index
            for index, key in enumerate(
                ai_report.result.get("recommended_priority_ids", [])
            )
        }
        recommendations = sorted(
            insights["priorities"],
            key=lambda row: (
                row["priority"] != "high",
                order.get(row["id"], 100),
                -row["score"],
                row["id"],
            ),
        )[:5]
    else:
        recommendations = insights["daily_recommendations"]
    recent_subjects = {}
    for row in (
        conversations.filter(subject__is_active=True)
        .order_by()
        .values(
            "subject_id",
            "subject__name",
        )
        .annotate(last_activity_at=Max("updated_at"))
        .order_by("-last_activity_at", "subject_id")[:5]
    ):
        recent_subjects.setdefault(
            str(row["subject_id"]),
            {
                "id": str(row["subject_id"]),
                "name": row["subject__name"],
                "last_activity_at": row["last_activity_at"],
            },
        )
    practices = PracticeAnswer.objects.filter(
        owner=user, topic__subject__is_active=True
    )
    if subject:
        practices = practices.filter(topic__subject=subject)
    for row in (
        practices.order_by()
        .values("topic__subject_id", "topic__subject__name")
        .annotate(
            last_activity_at=Max("created_at"),
        )
        .order_by("-last_activity_at", "topic__subject_id")[:5]
    ):
        key = str(row["topic__subject_id"])
        old = recent_subjects.get(key)
        if not old or row["last_activity_at"] > old["last_activity_at"]:
            recent_subjects[key] = {
                "id": key,
                "name": row["topic__subject__name"],
                "last_activity_at": row["last_activity_at"],
            }
    recent_subject_rows = sorted(
        recent_subjects.values(), key=lambda row: row["last_activity_at"], reverse=True
    )
    known_subjects = set(recent_subjects)
    for row in learning["courses"]:
        if row["subject_id"] not in known_subjects:
            known_subjects.add(row["subject_id"])
            recent_subject_rows.append(
                {
                    "id": row["subject_id"],
                    "name": row["subject_name"],
                    "last_activity_at": None,
                }
            )
    notifications = visible_notifications(user)
    revision_items = StudyItem.objects.filter(
        owner=user, kind="revision", completed=False
    )
    return {
        "profile": UserSerializer(user).data,
        "progress": metrics,
        "continue_learning": [
            row
            for row in learning["courses"]
            if row["completed_lessons"] < row["total_lessons"]
        ][:5],
        "recent_subjects": recent_subject_rows[:5],
        "conversations": list(
            conversations.values("id", "title", "subject_id", "updated_at")[:5]
        ),
        "documents": list(
            Document.objects.filter(owner=user)
            .exclude(state="deleting")
            .order_by("-updated_at", "-pk")
            .values("id", "name", "state", "updated_at")[:5]
        ),
        "recent_assessments": list(
            attempts.values("id", "assessment__title", "state", "submitted_at")[:5]
        ),
        "running_assessments": list(
            attempts.filter(state="running", deadline__gt=now)
            .order_by("deadline", "pk")
            .values("id", "assessment__title", "deadline")[:5]
        ),
        "upcoming_events": list(
            events.filter(starts_at__lte=now + timedelta(days=30)).values(
                "id", "title", "kind", "starts_at", "ends_at", "subject_id"
            )[:5]
        ),
        "upcoming_tests": list(
            events.filter(kind="exam").values(
                "id", "title", "starts_at", "ends_at", "subject_id"
            )[:5]
        ),
        "study_goals": list(
            plans.values("id", "title", "goal", "starts_on", "ends_on", "exam_date")[:5]
        ),
        "recommended_topics": metrics["recommendations"],
        "revision_items": list(
            revision_items.order_by("due_at", "pk").values("id", "title", "due_at")[:5]
        ),
        "subscription": quota_summary(user, subject=subject),
        "notifications": list(
            notifications.values(
                "id", "kind", "title", "body", "action_url", "read_at", "created_at"
            )[:5]
        ),
        "unread_notifications": notifications.filter(read_at__isnull=True).count(),
        "generated_at": now,
        "insights": insights,
        "daily_recommendations": recommendations,
        "ai_personalization": {
            "available": ai_report is not None,
            "request_id": str(ai_report.request_id) if ai_report else None,
            "result": ai_report.result if ai_report else None,
        },
    }
