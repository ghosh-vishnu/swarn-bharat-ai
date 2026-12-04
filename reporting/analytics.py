from collections import defaultdict

from django.conf import settings
from django.db.models import Count, Q
from django.utils import timezone

from assessments.models import Attempt, PracticeAnswer
from knowledge.models import Topic, published_contents, visible_topic_ids
from student_tools.models import CourseEnrollment, StudyTask

from .models import LearningPolicy


def learning_progress(user, subject=None):
    from student_tools.course_services import available_lessons
    available = available_lessons()
    visible_lesson = Q(course__lessons__in=available)
    completed_lesson = Q(
        lesson_progress__completed=True,
        lesson_progress__lesson__in=available,
    )
    enrollments = CourseEnrollment.objects.filter(owner=user)
    tasks = StudyTask.objects.filter(plan__owner=user, plan__status="active")
    if subject:
        enrollments = enrollments.filter(course__subject=subject)
        tasks = tasks.filter(plan__subject=subject)
    enrollments = enrollments.filter(
        course__status="published", course__subject__is_active=True
    )
    counts = tasks.aggregate(
        total=Count("pk"),
        completed=Count("pk", filter=Q(status="completed")),
        planned=Count("pk", filter=Q(status="planned")),
        skipped=Count("pk", filter=Q(status="skipped")),
        overdue=Count(
            "pk", filter=Q(status="planned", scheduled_on__lt=timezone.localdate())
        ),
    )
    courses = []
    # Counts use DISTINCT to avoid multiplying lessons by progress rows.
    rows = (
        enrollments.select_related("course", "course__subject")
        .annotate(
            total_lessons=Count(
                "course__lessons", filter=visible_lesson, distinct=True
            ),
            completed_lessons=Count(
                "lesson_progress", filter=completed_lesson, distinct=True
            ),
        )
        .order_by("-updated_at", "-pk")
    )
    for row in rows:
        courses.append(
            {
                "enrollment_id": str(row.pk),
                "course_id": str(row.course_id),
                "title": row.course.title,
                "subject_id": str(row.course.subject_id),
                "subject_name": row.course.subject.name,
                "status": 'completed' if row.total_lessons and row.completed_lessons == row.total_lessons else 'active',
                "total_lessons": row.total_lessons,
                "completed_lessons": row.completed_lessons,
                "progress_percent": round(
                    row.completed_lessons * 100 / row.total_lessons
                )
                if row.total_lessons
                else 0,
            }
        )
    return {"courses": courses, "study_tasks": counts}


def progress(user, subject=None):
    from .outcomes import outcome_analytics
    totals = defaultdict(
        lambda: {"correct": 0, "incorrect": 0, "unanswered": 0, "attempted": 0}
    )
    subjects = defaultdict(lambda: {"correct": 0, "attempted": 0})
    days = defaultdict(lambda: {"correct": 0, "attempted": 0})
    evidence = []
    practices = PracticeAnswer.objects.filter(owner=user, correct__isnull=False)
    attempts = Attempt.objects.filter(owner=user, state="submitted")
    if subject:
        practices = practices.filter(topic__subject=subject)
        attempts = attempts.filter(
            questions__contains=[{"subject_id": str(subject.pk)}]
        )
    for practice in practices.select_related("topic").iterator():
        evidence.append(
            (
                str(practice.topic_id),
                str(practice.topic.subject_id),
                practice.correct,
                practice.created_at,
            )
        )
    attempt_count = 0
    for attempt in attempts.iterator():
        attempt_count += 1
        for q in attempt.result.get("questions", []):
            if subject and q.get("subject_id") != str(subject.pk):
                continue
            evidence.append(
                (
                    q.get("topic_id"),
                    q.get("subject_id"),
                    q.get("correct"),
                    attempt.submitted_at,
                )
            )
    correct = incorrect = unanswered = 0
    for topic, subject_id, ok, at in evidence:
        row = totals[topic]
        if ok is None:
            row["unanswered"] += 1
            unanswered += 1
            continue
        row["attempted"] += 1
        row["correct" if ok else "incorrect"] += 1
        subjects[subject_id]["attempted"] += 1
        subjects[subject_id]["correct"] += int(ok)
        day = timezone.localdate(at).isoformat()
        days[day]["attempted"] += 1
        days[day]["correct"] += int(ok)
        correct += int(ok)
        incorrect += int(not ok)
    policy = LearningPolicy.objects.filter(name="default").first()
    minimum = policy.minimum_answers if policy else settings.ANALYTICS_MINIMUM_ANSWERS
    threshold = (
        policy.weak_accuracy_percent if policy else settings.ANALYTICS_WEAK_ACCURACY
    )
    limit = (
        policy.recommendation_limit
        if policy
        else settings.ANALYTICS_RECOMMENDATION_LIMIT
    )
    topics = {
        str(t.pk): t
        for t in Topic.objects.filter(
            pk__in=visible_topic_ids(), id__in=[key for key in totals if key]
        ).select_related("subject")
    }
    rows = []
    weak = []
    for topic_id, row in totals.items():
        accuracy = (
            round(row["correct"] * 100 / row["attempted"], 2)
            if row["attempted"]
            else None
        )
        entry = {
            "topic_id": topic_id,
            "name": topics[topic_id].name if topic_id in topics else "Archived topic",
            **row,
            "accuracy_percent": accuracy,
        }
        rows.append(entry)
        if topic_id in topics and row["attempted"] >= minimum and accuracy < threshold:
            weak.append(entry)
    weak.sort(key=lambda x: (x["accuracy_percent"], -x["attempted"], x["topic_id"]))
    weak = weak[:limit]
    recommendations = []
    contents = defaultdict(list)
    for item in published_contents().filter(topic_id__in=[x["topic_id"] for x in weak]):
        if len(contents[str(item.topic_id)]) < 3:
            contents[str(item.topic_id)].append(
                {"id": str(item.pk), "title": item.active_version.title}
            )
    from assessments.services import visible_questions

    questions = defaultdict(list)
    for q in (
        visible_questions()
        .filter(topic_id__in=[x["topic_id"] for x in weak])
        .only("id", "topic_id")
    ):
        if len(questions[str(q.topic_id)]) < 5:
            questions[str(q.topic_id)].append(str(q.pk))
    for row in weak:
        recommendations.append(
            {
                "topic_id": row["topic_id"],
                "reason": f"{row['correct']} correct out of {row['attempted']} answered questions ({row['accuracy_percent']}% accuracy), below {threshold}%.",
                "content": contents[row["topic_id"]],
                "question_ids": questions[row["topic_id"]],
            }
        )
    return {
        "attempted_questions": correct + incorrect,
        "correct": correct,
        "incorrect": incorrect,
        "unanswered": unanswered,
        "accuracy_percent": round(correct * 100 / (correct + incorrect), 2)
        if correct + incorrect
        else None,
        "assessment_attempts": attempt_count,
        "topics": rows,
        "subjects": [
            {
                "subject_id": key,
                **row,
                "accuracy_percent": round(row["correct"] * 100 / row["attempted"], 2),
            }
            for key, row in subjects.items()
        ],
        "trends": [
            {
                "day": key,
                **row,
                "accuracy_percent": round(row["correct"] * 100 / row["attempted"], 2),
            }
            for key, row in sorted(days.items())
        ],
        "weak_topics": weak,
        "recommendations": recommendations,
        "learning": learning_progress(user, subject=subject),
        "outcomes": outcome_analytics(user, subject=subject),
    }
