from collections import defaultdict

from django.conf import settings

from assessments.models import Attempt, PracticeAnswer
from knowledge.models import Topic, published_contents, visible_topic_ids

from .models import LearningPolicy


def progress(user):
    totals = defaultdict(
        lambda: {"correct": 0, "incorrect": 0, "unanswered": 0, "attempted": 0}
    )
    subjects = defaultdict(lambda: {"correct": 0, "attempted": 0})
    days = defaultdict(lambda: {"correct": 0, "attempted": 0})
    evidence = []
    for practice in (
        PracticeAnswer.objects.filter(owner=user, correct__isnull=False)
        .select_related("topic")
        .iterator()
    ):
        evidence.append(
            (
                str(practice.topic_id),
                str(practice.topic.subject_id),
                practice.correct,
                practice.created_at,
            )
        )
    attempt_count = 0
    for attempt in Attempt.objects.filter(owner=user, state="submitted").iterator():
        attempt_count += 1
        for q in attempt.result.get("questions", []):
            evidence.append(
                (
                    q.get("topic_id"),
                    q.get("subject_id"),
                    q.get("correct"),
                    attempt.submitted_at,
                )
            )
    correct = incorrect = unanswered = 0
    for topic, subject, ok, at in evidence:
        row = totals[topic]
        if ok is None:
            row["unanswered"] += 1
            unanswered += 1
            continue
        row["attempted"] += 1
        row["correct" if ok else "incorrect"] += 1
        subjects[subject]["attempted"] += 1
        subjects[subject]["correct"] += int(ok)
        day = at.date().isoformat()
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
        for t in Topic.objects.filter(pk__in=visible_topic_ids()).select_related(
            "subject"
        )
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
    }
