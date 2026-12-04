from collections import defaultdict
from datetime import timedelta

from django.db.models import Count, Q
from django.utils import timezone

from assessments.models import Attempt, PracticeAnswer
from student_tools.course_services import available_lessons
from student_tools.models import CourseEnrollment, FlashcardReview, LessonProgress
from student_tools.productivity import productivity


def outcome_analytics(user, subject=None):
    """Distinguish completed learning activities from measured assessment outcomes."""
    lessons = LessonProgress.objects.filter(
        enrollment__owner=user,
        lesson__in=available_lessons(),
        enrollment__course__status="published",
        enrollment__course__subject__is_active=True,
    ).select_related("lesson", "enrollment__course")
    practices = PracticeAnswer.objects.filter(owner=user, correct__isnull=False)
    attempts = Attempt.objects.filter(owner=user, state="submitted")
    reviews = FlashcardReview.objects.filter(owner=user)
    if subject:
        lessons = lessons.filter(enrollment__course__subject=subject)
        practices = practices.filter(topic__subject=subject)
        reviews = reviews.filter(card__deck__subject=subject)
    enrollments = CourseEnrollment.objects.filter(
        owner=user, course__status="published", course__subject__is_active=True
    )
    if subject:
        enrollments = enrollments.filter(course__subject=subject)
    completed_ids = set(
        lessons.filter(completed=True).values_list("lesson_id", flat=True)
    )
    outcomes = defaultdict(lambda: {"completed_lessons": 0, "total_lessons": 0})
    for row in (
        available_lessons()
        .filter(course__in=enrollments.values("course_id"))
        .iterator()
    ):
        for outcome in row.outcomes:
            key = (str(row.course_id), outcome)
            outcomes[key]["total_lessons"] += 1
            outcomes[key]["completed_lessons"] += int(row.pk in completed_ids)
    # Fixed windows, explicit denominators and no proficiency inferred from study/chat time.
    now = timezone.now()
    windows = []
    for label, low, high in [
        ("previous_14_days", now - timedelta(days=28), now - timedelta(days=14)),
        ("latest_14_days", now - timedelta(days=14), now),
    ]:
        answers = practices.filter(created_at__gte=low, created_at__lt=high).aggregate(
            total=Count("id"), correct=Count("id", filter=Q(correct=True))
        )
        total, correct = answers["total"], answers["correct"]
        for attempt in attempts.filter(
            submitted_at__gte=low, submitted_at__lt=high
        ).iterator():
            for item in attempt.result.get("questions", []):
                if subject and item.get("subject_id") != str(subject.pk):
                    continue
                if item.get("correct") is not None:
                    total += 1
                    correct += int(item["correct"] is True)
        windows.append(
            {
                "window": label,
                "from": low,
                "to": high,
                "graded_answers": total,
                "correct": correct,
                "accuracy_percent": round(correct * 100 / total, 2) if total else None,
            }
        )
    delta = None
    if all(row["graded_answers"] >= 5 for row in windows):
        delta = round(
            windows[1]["accuracy_percent"] - windows[0]["accuracy_percent"], 2
        )
    revision = reviews.filter(reviewed_at__gte=now - timedelta(days=30)).aggregate(
        total=Count("id"),
        remembered=Count("id", filter=Q(outcome="remembered")),
        difficult=Count("id", filter=Q(outcome="difficult")),
    )
    return {
        "method": "learning_evidence_v1",
        "course_outcomes": [
            {
                "course_id": course,
                "outcome": outcome,
                **value,
                "evidence_type": "lesson_completion",
                "verified_mastery": False,
            }
            for (course, outcome), value in sorted(outcomes.items())
        ],
        "performance_windows": windows,
        "accuracy_change_percentage_points": delta,
        "minimum_answers_per_window": 5,
        "revision_last_30_days": {**revision, "evidence_type": "student_self_report"},
        "productivity": productivity(user, subject),
        "limitations": [
            "Lesson completion does not certify mastery.",
            "Repeated questions can affect accuracy; windows are descriptive, not controlled tests.",
            "Flashcard self-reports do not establish long-term retention.",
            "No reliable completion-date or skill-proficiency prediction is made.",
        ],
    }
