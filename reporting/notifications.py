"""Durable, server-authored in-app notifications. No external messages are sent."""

from datetime import datetime, time, timedelta

from django.db.models import F, Q
from django.utils import timezone

from student_tools.models import AcademicEvent, StudyTask

from .models import Notification


def visible_notifications(user, respect_preferences=True):
    # Rescheduling, completing or deleting a source must remove obsolete reminders
    # from both the feed and its unread count, even before the next worker tick.
    from .models import NotificationPreference
    from universities.access import active_memberships
    result = Notification.objects.filter(owner=user).filter(
        Q(expires_at__isnull=True)|Q(expires_at__gt=timezone.now())
    ).filter(
        Q(kind=Notification.Kind.SYSTEM)
        | Q(kind="subscription")
        | (Q(kind="announcement", announcement__state="published") & (
            Q(announcement__institution__isnull=True) | Q(announcement__institution_id__in=active_memberships(user).values("institution_id"))))
        | Q(kind=Notification.Kind.LEARNING, expires_at__gt=timezone.now())
        | Q(
            kind=Notification.Kind.CALENDAR,
            event__owner=user,
            event__completed=False,
            event__updated_at=F("source_updated_at"),
            event__ends_at__gt=timezone.now(),
        )
        | Q(
            kind=Notification.Kind.STUDY,
            task__plan__owner=user,
            task__status="planned",
            task__plan__status="active",
            task__updated_at=F("source_updated_at"),
        )
    )
    preferences = NotificationPreference.objects.filter(owner=user).first()
    if preferences and respect_preferences:
        for kind, field in [("calendar", "in_app_calendar"), ("study", "in_app_study"), ("learning", "in_app_learning"), ("subscription", "in_app_subscription"), ("announcement", "in_app_announcements")]:
            if not getattr(preferences, field):
                result = result.exclude(kind=kind)
    return result


def generate_reminders(now=None):
    """Safe to retry and run concurrently; uniqueness is enforced by PostgreSQL.

    Calendar reminders cover the next 24 hours (including ongoing events).
    Study reminders include today's and overdue planned tasks in active plans.
    Source versions let rescheduled items receive a fresh reminder without
    reopening one already read for the same schedule.
    """
    now = now or timezone.now()
    created = 0
    eligible = Q(owner__is_active=True, owner__status="active")
    events = AcademicEvent.objects.filter(
        eligible,
        completed=False,
        starts_at__lte=now + timedelta(hours=24),
        ends_at__gt=now,
    ).order_by("pk")
    for event in events.iterator(chunk_size=500):
        _, new = Notification.objects.get_or_create(
            owner_id=event.owner_id,
            deduplication_key=f"calendar:{event.pk}:{event.updated_at.isoformat()}",
            defaults={
                "kind": Notification.Kind.CALENDAR,
                "title": event.title,
                "body": f"{event.get_kind_display()} starts at {event.starts_at.isoformat()}.",
                "action_url": f"/api/v1/calendar-events/{event.pk}",
                "event": event,
                "source_updated_at": event.updated_at,
            },
        )
        created += int(new)
    tasks = (
        StudyTask.objects.filter(
            plan__owner__is_active=True,
            plan__owner__status="active",
            plan__status="active",
            status="planned",
            scheduled_on__lte=timezone.localdate(now),
        )
        .select_related("plan")
        .order_by("pk")
    )
    for task in tasks.iterator(chunk_size=500):
        _, new = Notification.objects.get_or_create(
            owner_id=task.plan.owner_id,
            deduplication_key=f"study:{task.pk}:{task.updated_at.isoformat()}",
            defaults={
                "kind": Notification.Kind.STUDY,
                "title": task.title,
                "body": f"Study task scheduled for {task.scheduled_on.isoformat()}.",
                "action_url": f"/api/v1/study-tasks/{task.pk}",
                "task": task,
                "source_updated_at": task.updated_at,
            },
        )
        created += int(new)
    return created


def generate_learning_reminders():
    from django.db import transaction

    from accounts.models import User

    from .insights import student_insights

    today = timezone.localdate()
    start = timezone.make_aware(datetime.combine(today, time.min))
    expires = timezone.make_aware(datetime.combine(today + timedelta(days=1), time.min))
    created = 0
    owners = User.objects.filter(
        is_active=True,
        status="active",
        is_staff=False,
        is_superuser=False,
        groups__name="student",
    ).exclude(groups__name__in=["admin", "content_reviewer"])
    for user in owners.iterator(chunk_size=100):
        if (
            Notification.objects.filter(
                owner=user, kind="learning", created_at__gte=start
            ).count()
            >= 3
        ):
            continue
        candidates = [
            row
            for row in student_insights(user)["priorities"]
            if row["kind"] in ["weak_topic", "course", "profile"]
        ]
        with transaction.atomic():
            locked = User.objects.select_for_update().get(pk=user.pk)
            if not locked.is_active or locked.status != "active":
                continue
            remaining = (
                3
                - Notification.objects.filter(
                    owner=user, kind="learning", created_at__gte=start
                ).count()
            )
            for row in candidates:
                if remaining <= 0:
                    break
                _, new = Notification.objects.get_or_create(
                    owner=user,
                    deduplication_key=f"learning:{today.isoformat()}:{row['id']}",
                    defaults={
                        "kind": "learning",
                        "title": row["title"][:200],
                        "body": row["reason"],
                        "action_url": row["action_url"],
                        "expires_at": expires,
                    },
                )
                remaining -= int(new)
                created += int(new)
    return created
