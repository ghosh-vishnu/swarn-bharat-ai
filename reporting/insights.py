from datetime import datetime, time, timedelta

from django.db.models import Count
from django.db.models.functions import TruncDate
from django.utils import timezone

from accounts.profiles import completeness
from ai_tutor.models import ChatRun
from assessments.models import Attempt, PracticeAnswer
from student_tools.models import AcademicEvent, LessonProgress, StudyTask

from .analytics import progress


def activity_insights(user, subject=None):
    today = timezone.localdate()
    start = today - timedelta(days=29)
    since = timezone.make_aware(datetime.combine(start, time.min))
    until = timezone.make_aware(datetime.combine(today + timedelta(days=1), time.min))
    sources = [
        (
            "practice_answers",
            PracticeAnswer.objects.filter(owner=user),
            "created_at",
            "topic__subject",
        ),
        (
            "assessments",
            Attempt.objects.filter(owner=user, state="submitted"),
            "submitted_at",
            None,
        ),
        (
            "study_tasks",
            StudyTask.objects.filter(plan__owner=user, status="completed"),
            "completed_at",
            "plan__subject",
        ),
        (
            "lessons",
            LessonProgress.objects.filter(enrollment__owner=user, completed=True),
            "completed_at",
            "enrollment__course__subject",
        ),
        (
            "ai_sessions",
            ChatRun.objects.filter(owner=user, state="completed"),
            "created_at",
            "conversation__subject",
        ),
    ]
    days = {}
    totals = {}
    for name, qs, field, subject_field in sources:
        if subject:
            qs = (
                qs.filter(**{subject_field: subject})
                if subject_field
                else qs.filter(questions__contains=[{"subject_id": str(subject.pk)}])
            )
        qs = qs.filter(**{field + "__gte": since, field + "__lt": until})
        counts = (
            qs.order_by()
            .annotate(day=TruncDate(field))
            .values("day")
            .annotate(count=Count("pk"))
        )
        total = 0
        for row in counts:
            days.setdefault(row["day"], {})[name] = row["count"]
            total += row["count"]
        totals[name] = total
    cursor = today if today in days else today - timedelta(days=1)
    streak = 0
    while cursor in days and cursor >= start:
        streak += 1
        cursor -= timedelta(days=1)
    return {
        "window_start": start.isoformat(),
        "window_end": today.isoformat(),
        "active_days": len(days),
        "current_streak_days": streak,
        "totals": totals,
        "days": [
            {
                "day": (start + timedelta(days=i)).isoformat(),
                **{
                    name: days.get(start + timedelta(days=i), {}).get(name, 0)
                    for name in totals
                },
            }
            for i in range(30)
        ],
        "limitation": "Activity counts measure engagement, not skill proficiency. Streak is measured within this 30-day window.",
    }


def student_insights(user, subject=None, metrics=None):
    metrics = metrics if metrics is not None else progress(user, subject=subject)
    today = timezone.localdate()
    now = timezone.now()
    priorities = []
    tasks = StudyTask.objects.filter(
        plan__owner=user, plan__status="active", status="planned"
    )
    events = AcademicEvent.objects.filter(
        owner=user,
        completed=False,
        ends_at__gt=now,
        starts_at__lt=now + timedelta(days=7),
    )
    if subject:
        tasks = tasks.filter(plan__subject=subject)
        events = events.filter(subject=subject)
    for task in tasks.order_by("scheduled_on", "pk")[:10]:
        days = (task.scheduled_on - today).days
        if days > 7:
            continue
        priorities.append(
            {
                "id": f"task:{task.pk}",
                "kind": "study_task",
                "title": task.title,
                "priority": "high" if days <= 0 else "medium",
                "score": 100 if days < 0 else 90 if days == 0 else 60 - days,
                "reason": f"Scheduled for {task.scheduled_on.isoformat()}; task is still planned.",
                "action_url": f"/api/v1/study-tasks/{task.pk}",
                "due_at": task.scheduled_on.isoformat(),
            }
        )
    for event in events.order_by("starts_at", "pk")[:10]:
        days = (timezone.localdate(event.starts_at) - today).days
        priorities.append(
            {
                "id": f"event:{event.pk}",
                "kind": "calendar",
                "title": event.title,
                "priority": "high" if days <= 1 else "medium",
                "score": 110 if days <= 1 else 80 - days,
                "reason": f"{event.get_kind_display()} at {event.starts_at.isoformat()}.",
                "action_url": f"/api/v1/calendar-events/{event.pk}",
                "due_at": event.starts_at.isoformat(),
            }
        )
    for topic in metrics["weak_topics"]:
        priorities.append(
            {
                "id": f"topic:{topic['topic_id']}",
                "kind": "weak_topic",
                "title": f"Revise {topic['name']}",
                "priority": "medium",
                "score": 70,
                "reason": f"{topic['correct']}/{topic['attempted']} answered questions correct ({topic['accuracy_percent']}%).",
                "action_url": f"/api/v1/topics/{topic['topic_id']}",
                "due_at": None,
            }
        )
    for course in metrics["learning"]["courses"]:
        if course["completed_lessons"] < course["total_lessons"]:
            priorities.append(
                {
                    "id": f"course:{course['course_id']}",
                    "kind": "course",
                    "title": f"Continue {course['title']}",
                    "priority": "normal",
                    "score": 40,
                    "reason": f"{course['completed_lessons']} of {course['total_lessons']} available lessons completed.",
                    "action_url": f"/api/v1/course-enrollments/{course['enrollment_id']}/progress",
                    "due_at": None,
                }
            )
    completion = completeness(user)
    if completion["missing_fields"]:
        priorities.append(
            {
                "id": "profile:complete",
                "kind": "profile",
                "title": "Complete your academic profile",
                "priority": "normal",
                "score": 20,
                "reason": f"{completion['percent']}% of listed profile fields completed.",
                "action_url": "/api/v1/me/profile-completeness",
                "due_at": None,
            }
        )
    priorities.sort(key=lambda row: (-row["score"], row["due_at"] or "", row["id"]))
    periods = []
    for low, high in [
        (today - timedelta(days=6), today),
        (today - timedelta(days=13), today - timedelta(days=7)),
    ]:
        rows = [
            row
            for row in metrics["trends"]
            if low.isoformat() <= row["day"] <= high.isoformat()
        ]
        attempted = sum(row["attempted"] for row in rows)
        correct = sum(row["correct"] for row in rows)
        periods.append(
            {
                "from": low.isoformat(),
                "to": high.isoformat(),
                "attempted": attempted,
                "correct": correct,
                "accuracy_percent": round(correct * 100 / attempted, 2)
                if attempted
                else None,
            }
        )
    from .models import LearningPolicy

    policy = LearningPolicy.objects.filter(name="default").first()
    from django.conf import settings

    minimum = policy.minimum_answers if policy else settings.ANALYTICS_MINIMUM_ANSWERS
    enough = all(period["attempted"] >= minimum for period in periods)
    delta = (
        round(periods[0]["accuracy_percent"] - periods[1]["accuracy_percent"], 2)
        if enough
        else None
    )
    return {
        "date": today.isoformat(),
        "subject_id": str(subject.pk) if subject else None,
        "profile_completeness": completion,
        "priorities": priorities[:20],
        "daily_recommendations": priorities[:5],
        "activity": activity_insights(user, subject),
        "performance": {
            "current_week": periods[0],
            "previous_week": periods[1],
            "accuracy_change_percentage_points": delta,
            "minimum_answers_per_period": minimum,
            "evidence_status": "sufficient" if enough else "insufficient",
            "interpretation": "Weekly answered-question accuracy; question difficulty and subject mix may differ.",
        },
        "recommendation_method": "Due/overdue work first, then sufficiently evidenced weak topics, unfinished courses and missing profile fields.",
    }
