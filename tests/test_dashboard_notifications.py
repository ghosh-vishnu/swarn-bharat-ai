from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from ai_tutor.models import Conversation
from assessments.models import Assessment, Attempt
from knowledge.models import Subject
from reporting.models import Notification
from reporting.notifications import generate_reminders
from reporting.tasks import generate_student_reminders
from student_tools.models import (
    AcademicEvent,
    Course,
    CourseEnrollment,
    CourseLesson,
    LessonProgress,
    StudyPlan,
    StudyTask,
)

pytestmark = pytest.mark.django_db


def client_for(user):
    client = APIClient()
    client.force_authenticate(user)
    return client


def event_for(user, **kwargs):
    now = timezone.now()
    return AcademicEvent.objects.create(
        owner=user,
        title="Upcoming exam",
        kind="exam",
        starts_at=now + timedelta(hours=2),
        ends_at=now + timedelta(hours=3),
        **kwargs,
    )


def task_for(user):
    today = timezone.localdate()
    plan = StudyPlan.objects.create(
        owner=user,
        title="Exam preparation",
        goal="Revise AI",
        starts_on=today - timedelta(days=2),
        ends_on=today + timedelta(days=3),
    )
    return StudyTask.objects.create(
        plan=plan, title="Revise embeddings", scheduled_on=today - timedelta(days=1)
    )


@pytest.mark.parametrize(
    "url",
    [
        "/dashboard",
        "/progress",
        "/conversations",
        "/calendar-events",
        "/notifications",
        "/notifications/unread-count",
        "/notifications/mark-all-read",
    ],
)
def test_dashboard_routes_require_authentication(url):
    client = APIClient()
    response = (
        client.post("/api/v1" + url)
        if url.endswith("mark-all-read")
        else client.get("/api/v1" + url)
    )
    assert response.status_code == 401


def test_empty_dashboard_has_real_zero_states_and_no_writes(academy_users):
    client = client_for(academy_users["student"])
    response = client.get("/api/v1/dashboard")
    assert response.status_code == 200, response.data
    data = response.data
    assert data["progress"]["accuracy_percent"] is None
    assert data["progress"]["learning"]["study_tasks"]["total"] == 0
    for field in [
        "continue_learning",
        "recent_subjects",
        "conversations",
        "documents",
        "recent_assessments",
        "running_assessments",
        "upcoming_events",
        "upcoming_tests",
        "study_goals",
        "notifications",
    ]:
        assert data[field] == []
    assert data["unread_notifications"] == 0
    assert not Notification.objects.exists()


def test_personalized_dashboard_and_related_feeds_are_owner_scoped(academy_users):
    user, other = academy_users["student"], academy_users["author"]
    subject = Subject.objects.create(name="AI", slug="ai")
    conversation = Conversation.objects.create(
        owner=user, title="My AI discussion", subject=subject
    )
    Conversation.objects.create(
        owner=other, title="Private conversation", subject=subject
    )
    event = event_for(user, subject=subject)
    event_for(other, subject=subject)
    task = task_for(user)
    task_for(other)
    generate_reminders()
    client = client_for(user)
    data = client.get("/api/v1/dashboard").data
    assert data["profile"]["email"] == user.email
    assert [str(row["id"]) for row in data["conversations"]] == [str(conversation.pk)]
    assert [str(row["id"]) for row in data["upcoming_tests"]] == [str(event.pk)]
    assert data["recent_subjects"][0]["id"] == str(subject.pk)
    assert data["progress"]["learning"]["study_tasks"]["overdue"] == 1
    assert [str(row["id"]) for row in data["study_goals"]] == [str(task.plan_id)]
    assert data["unread_notifications"] == 2
    assert client.get("/api/v1/conversations").data["count"] == 1
    assert client.get("/api/v1/calendar-events").data["count"] == 1
    assert client.get("/api/v1/notifications").data["count"] == 2


def test_reminder_retries_and_source_changes_do_not_leave_stale_notifications(
    academy_users,
):
    user = academy_users["student"]
    event = event_for(user)
    task = task_for(user)
    assert generate_student_reminders() == 2
    assert generate_student_reminders() == 0
    client = client_for(user)
    event.starts_at += timedelta(days=3)
    event.ends_at += timedelta(days=3)
    event.save()
    task.status = "completed"
    task.completed_at = timezone.now()
    task.save()
    assert client.get("/api/v1/notifications").data["count"] == 0
    assert client.get("/api/v1/notifications/unread-count").data["unread_count"] == 0
    assert generate_reminders() == 0
    event.starts_at -= timedelta(days=3)
    event.ends_at -= timedelta(days=3)
    event.save()
    assert generate_reminders() == 1
    assert client.get("/api/v1/notifications").data["count"] == 1
    event.delete()
    assert client.get("/api/v1/notifications").data["count"] == 0


def test_notifications_read_unread_filters_and_privacy(academy_users):
    user, other = academy_users["student"], academy_users["author"]
    event_for(user)
    event_for(other)
    task_for(user)
    generate_reminders()
    client = client_for(user)
    notification = Notification.objects.filter(owner=user).first()
    url = f"/api/v1/notifications/{notification.pk}"
    assert client_for(other).get(url).status_code == 404
    assert client_for(other).patch(url, {"is_read": True}).status_code == 404
    assert client.post("/api/v1/notifications", {"title": "Forged"}).status_code == 405
    assert client.delete(url).status_code == 405
    assert client.patch(url, {"title": "Forged"}).status_code == 400
    assert client.get("/api/v1/notifications?unread=maybe").status_code == 400
    assert client.get("/api/v1/notifications?kind=invalid").status_code == 400
    read = client.patch(url, {"is_read": True, "title": "Forged"})
    assert read.status_code == 200 and read.data["title"] != "Forged"
    assert read.data["is_read"] is True
    timestamp = read.data["read_at"]
    assert client.patch(url, {"is_read": True}).data["read_at"] == timestamp
    assert client.get("/api/v1/notifications?unread=true").data["count"] == 1
    assert client.get("/api/v1/notifications?unread=false").data["count"] == 1
    assert client.get("/api/v1/notifications?kind=calendar").data["count"] == 1
    assert client.get("/api/v1/notifications/unread-count").data["unread_count"] == 1
    assert client.post("/api/v1/notifications/mark-all-read").data["updated"] == 1
    assert client.post("/api/v1/notifications/mark-all-read").data["updated"] == 0
    assert Notification.objects.filter(owner=other, read_at__isnull=True).count() == 1
    assert client.patch(url, {"is_read": False}).data["is_read"] is False


def test_reminders_exclude_completed_future_and_inactive_sources(academy_users):
    user = academy_users["student"]
    event_for(user, completed=True)
    event = event_for(user)
    event.starts_at += timedelta(days=2)
    event.ends_at += timedelta(days=2)
    event.save()
    task = task_for(user)
    task.plan.status = "archived"
    task.plan.save()
    other = academy_users["author"]
    event_for(other)
    other.status = "suspended"
    other.save()
    assert generate_reminders() == 0


def test_dashboard_subject_validation_and_assessment_privacy(academy_users):
    user = academy_users["student"]
    subject = Subject.objects.create(name="AI", slug="ai")
    other = Subject.objects.create(name="Math", slug="math")
    assessment = Assessment.objects.create(
        owner=user, title="AI Quiz", kind="quiz", duration_seconds=60
    )
    running = Attempt.objects.create(
        owner=user,
        assessment=assessment,
        request_id=uuid4(),
        deadline=timezone.now() + timedelta(minutes=5),
        questions=[{"subject_id": str(subject.pk), "correct_answer": "secret"}],
    )
    client = client_for(user)
    for endpoint in ["dashboard", "progress"]:
        assert client.get(f"/api/v1/{endpoint}?subject=invalid").status_code == 400
        assert (
            client.get(
                f"/api/v1/{endpoint}?subject=00000000-0000-0000-0000-000000000000"
            ).status_code
            == 404
        )
    scoped = client.get(f"/api/v1/dashboard?subject={subject.pk}")
    assert scoped.status_code == 200, scoped.data
    assert [str(row["id"]) for row in scoped.data["running_assessments"]] == [
        str(running.pk)
    ]
    assert "secret" not in str(scoped.data)
    assert (
        client.get(f"/api/v1/dashboard?subject={other.pk}").data["running_assessments"]
        == []
    )
    assert (
        client_for(academy_users["author"])
        .get("/api/v1/dashboard")
        .data["running_assessments"]
        == []
    )


def test_course_progress_ignores_unavailable_lessons_and_counts_without_join_multiplication(
    phase2,
):
    user = phase2["student"]
    version = phase2["content"].active_version
    course = Course.objects.create(
        subject=phase2["subject"],
        created_by=phase2["author"],
        title="AI basics",
        slug="basics",
        status="published",
    )
    lessons = [
        CourseLesson.objects.create(
            course=course, content_version=version, title=f"Lesson {i}"
        )
        for i in range(3)
    ]
    enrollment = CourseEnrollment.objects.create(owner=user, course=course)
    for lesson in lessons[:2]:
        LessonProgress.objects.create(
            enrollment=enrollment,
            lesson=lesson,
            completed=True,
            completed_at=timezone.now(),
        )
    client = client_for(user)
    data = client.get("/api/v1/progress").data["learning"]["courses"][0]
    assert data["total_lessons"] == 3 and data["completed_lessons"] == 2
    assert data["progress_percent"] == 67
    assert len(client.get("/api/v1/dashboard").data["continue_learning"]) == 1
    lessons[2].is_active = False
    lessons[2].save()
    data = client.get("/api/v1/progress").data["learning"]["courses"][0]
    assert data["total_lessons"] == 2 and data["completed_lessons"] == 2
    assert client.get("/api/v1/dashboard").data["continue_learning"] == []
    assert (
        client_for(phase2["author"]).get("/api/v1/progress").data["learning"]["courses"]
        == []
    )


def test_progress_uses_scored_evidence_and_local_day_without_including_other_domains(
    phase2, settings
):
    settings.TIME_ZONE = "Asia/Kolkata"
    user = phase2["student"]
    assessment = Assessment.objects.create(
        owner=user, title="Scored quiz", kind="quiz", duration_seconds=60
    )
    other = Subject.objects.create(name="Mathematics", slug="mathematics")
    for subject_id, correct in [(phase2["subject"].pk, True), (other.pk, False)]:
        questions = [
            {
                "subject_id": str(subject_id),
                "topic_id": str(phase2["topic"].pk) if correct else None,
                "correct": correct,
            }
        ]
        Attempt.objects.create(
            owner=user,
            assessment=assessment,
            request_id=uuid4(),
            state="submitted",
            submitted_at=datetime(2026, 11, 30, 20, tzinfo=UTC),
            deadline=timezone.now(),
            questions=questions,
            result={"questions": questions},
        )
    client = client_for(user)
    overall = client.get("/api/v1/progress").data
    assert overall["attempted_questions"] == 2 and overall["accuracy_percent"] == 50
    assert overall["trends"][0]["day"] == "2026-12-01"
    scoped = client.get(f"/api/v1/progress?subject={phase2['subject'].pk}").data
    assert scoped["attempted_questions"] == 1 and scoped["accuracy_percent"] == 100
    assert scoped["assessment_attempts"] == 1
    assert (
        client_for(phase2["author"]).get("/api/v1/progress").data["attempted_questions"]
        == 0
    )


@pytest.mark.django_db(transaction=True)
def test_concurrent_reminder_workers_create_one_notification(academy_users):
    from concurrent.futures import ThreadPoolExecutor

    from django.db import close_old_connections

    event_for(academy_users["student"])

    def run():
        close_old_connections()
        try:
            return generate_reminders()
        finally:
            close_old_connections()

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sum(pool.map(lambda _: run(), range(2))) == 1
    assert Notification.objects.count() == 1


def test_notifications_are_paginated_and_api_schema_describes_read_actions(
    academy_users, settings
):
    settings.REST_FRAMEWORK = {**settings.REST_FRAMEWORK, "PAGE_SIZE": 2}
    # Existing global pagination class may have cached the page size at startup.
    client = client_for(academy_users["student"])
    for i in range(30):
        Notification.objects.create(
            owner=academy_users["student"],
            kind="system",
            title=f"Notice {i}",
            body="System notice",
            deduplication_key=f"system:{i}",
        )
    response = client.get("/api/v1/notifications")
    assert response.data["count"] == 30
    assert response.data["next"] is not None
    assert len(response.data["results"]) < 30
    schema = client.get(
        "/api/v1/schema", HTTP_ACCEPT="application/vnd.oai.openapi+json"
    ).data
    assert "patch" in schema["paths"]["/api/v1/notifications/{id}"]
    assert "post" in schema["paths"]["/api/v1/notifications/mark-all-read"]
    assert (
        schema["components"]["schemas"]["Notification"]["properties"]["is_read"]["type"]
        == "boolean"
    )
