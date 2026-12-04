from datetime import date, timedelta

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from knowledge.models import Subject, Topic
from student_tools.models import (
    AcademicEvent,
    Course,
    CourseEnrollment,
    FlashcardReview,
    StudyTask,
)

pytestmark = pytest.mark.django_db


def client_for(user):
    client = APIClient()
    client.force_authenticate(user)
    return client


def test_study_plan_tasks_are_owned_and_track_completion(academy_users):
    student = academy_users["student"]
    other = academy_users["author"]
    subject = Subject.objects.create(name="Math", slug="math")
    topic = Topic.objects.create(subject=subject, name="Algebra", slug="algebra")
    start = date.today()
    plan_response = client_for(student).post(
        "/api/v1/study-plans",
        {
            "subject": str(subject.pk),
            "title": "Exam revision",
            "goal": "Finish algebra",
            "starts_on": start.isoformat(),
            "ends_on": (start + timedelta(days=7)).isoformat(),
            "exam_date": (start + timedelta(days=8)).isoformat(),
        },
        format="json",
    )
    assert plan_response.status_code == 201, plan_response.data
    plan_id = plan_response.data["id"]
    task_response = client_for(student).post(
        "/api/v1/study-tasks",
        {
            "plan": plan_id,
            "topic": str(topic.pk),
            "title": "Revise equations",
            "scheduled_on": (start + timedelta(days=5)).isoformat(),
            "estimated_minutes": 45,
        },
        format="json",
    )
    assert task_response.status_code == 201, task_response.data
    task_id = task_response.data["id"]
    shortened = client_for(student).patch(
        f"/api/v1/study-plans/{plan_id}",
        {"ends_on": (start + timedelta(days=3)).isoformat()},
        format="json",
    )
    assert shortened.status_code == 400
    complete = client_for(student).patch(
        f"/api/v1/study-tasks/{task_id}",
        {"status": StudyTask.Status.COMPLETED},
        format="json",
    )
    assert complete.status_code == 200
    assert StudyTask.objects.get(pk=task_id).completed_at is not None
    assert client_for(other).get(f"/api/v1/study-plans/{plan_id}").status_code == 404
    assert client_for(other).get(f"/api/v1/study-tasks/{task_id}").status_code == 404


def test_study_plan_rejects_bad_dates_and_cross_subject_topics(academy_users):
    client = client_for(academy_users["student"])
    subject = Subject.objects.create(name="Physics", slug="physics")
    other_subject = Subject.objects.create(name="Chemistry", slug="chemistry")
    topic = Topic.objects.create(subject=other_subject, name="Atoms", slug="atoms")
    start = date.today()
    invalid = client.post(
        "/api/v1/study-plans",
        {
            "title": "Invalid plan",
            "starts_on": start.isoformat(),
            "ends_on": (start - timedelta(days=1)).isoformat(),
        },
        format="json",
    )
    assert invalid.status_code == 400
    plan = client.post(
        "/api/v1/study-plans",
        {
            "subject": str(subject.pk),
            "title": "Physics plan",
            "starts_on": start.isoformat(),
            "ends_on": (start + timedelta(days=5)).isoformat(),
        },
        format="json",
    )
    response = client.post(
        "/api/v1/study-tasks",
        {
            "plan": plan.data["id"],
            "topic": str(topic.pk),
            "title": "Wrong subject",
            "scheduled_on": start.isoformat(),
        },
        format="json",
    )
    assert response.status_code == 400


def test_flashcards_support_difficult_revision_and_private_review_history(
    academy_users,
):
    student = academy_users["student"]
    other = academy_users["author"]
    client = client_for(student)
    deck = client.post(
        "/api/v1/flashcard-decks",
        {"title": "Biology", "description": "Exam definitions"},
        format="json",
    )
    assert deck.status_code == 201, deck.data
    card = client.post(
        "/api/v1/flashcards",
        {"deck": deck.data["id"], "front": "Mitosis?", "back": "Cell division"},
        format="json",
    )
    assert card.status_code == 201, card.data
    card_id = card.data["id"]
    reviewed = client.post(
        f"/api/v1/flashcards/{card_id}/review",
        {"outcome": FlashcardReview.Outcome.DIFFICULT},
        format="json",
    )
    assert reviewed.status_code == 200
    assert reviewed.data["is_difficult"] is True
    assert client.get("/api/v1/flashcards?difficult=true").data["count"] == 1
    assert client.get("/api/v1/flashcard-reviews").data["count"] == 1
    assert client_for(other).get(f"/api/v1/flashcards/{card_id}").status_code == 404
    assert client_for(other).get("/api/v1/flashcard-reviews").data["count"] == 0


def test_flashcard_review_rejects_invalid_outcome_and_foreign_deck(academy_users):
    owner = academy_users["student"]
    other = academy_users["author"]
    deck = client_for(owner).post(
        "/api/v1/flashcard-decks", {"title": "Private deck"}, format="json"
    )
    forbidden = client_for(other).post(
        "/api/v1/flashcards",
        {"deck": deck.data["id"], "front": "Q", "back": "A"},
        format="json",
    )
    assert forbidden.status_code == 400
    card = client_for(owner).post(
        "/api/v1/flashcards",
        {"deck": deck.data["id"], "front": "Q", "back": "A"},
        format="json",
    )
    invalid = client_for(owner).post(
        f"/api/v1/flashcards/{card.data['id']}/review",
        {"outcome": "maybe"},
        format="json",
    )
    assert invalid.status_code == 400


def test_calendar_event_validation_filtering_and_ownership(academy_users):
    owner = academy_users["student"]
    other = academy_users["author"]
    start = timezone.now() + timedelta(days=1)
    event = client_for(owner).post(
        "/api/v1/calendar-events",
        {
            "title": "Midterm",
            "kind": AcademicEvent.Kind.EXAM,
            "starts_at": start.isoformat(),
            "ends_at": (start + timedelta(hours=2)).isoformat(),
        },
        format="json",
    )
    assert event.status_code == 201, event.data
    invalid = client_for(owner).post(
        "/api/v1/calendar-events",
        {
            "title": "Bad time",
            "kind": AcademicEvent.Kind.EXAM,
            "starts_at": start.isoformat(),
            "ends_at": start.isoformat(),
        },
        format="json",
    )
    assert invalid.status_code == 400
    upcoming = (
        client_for(owner)
        .get("/api/v1/calendar-events", {"from": start.isoformat(), "kind": "exam"})
        .data
    )
    upcoming = (
        upcoming.get("results", upcoming) if isinstance(upcoming, dict) else upcoming
    )
    assert len(upcoming) == 1
    assert (
        client_for(other).get(f"/api/v1/calendar-events/{event.data['id']}").status_code
        == 404
    )
    invalid_range = client_for(owner).get(
        "/api/v1/calendar-events",
        {"from": start.isoformat(), "to": (start - timedelta(days=1)).isoformat()},
    )
    assert invalid_range.status_code == 400


def test_student_tools_require_authentication():
    client = APIClient()
    assert client.get("/api/v1/study-plans").status_code == 401
    assert client.get("/api/v1/flashcard-decks").status_code == 401
    assert client.get("/api/v1/calendar-events").status_code == 401


def create_published_course(admin, subject, content_version):
    course = admin.post(
        "/api/v1/admin/courses",
        {
            "subject": str(subject.pk),
            "title": "Learning AI",
            "slug": "learning-ai",
            "description": "A verified introductory course.",
            "status": Course.Status.DRAFT,
        },
        format="json",
    )
    assert course.status_code == 201, course.data
    lesson = admin.post(
        "/api/v1/admin/course-lessons",
        {
            "course": course.data["id"],
            "content_version": str(content_version.pk),
            "title": "Embeddings",
            "description": "Read the reviewed lesson.",
            "position": 1,
        },
        format="json",
    )
    assert lesson.status_code == 201, lesson.data
    published = admin.patch(
        f"/api/v1/admin/courses/{course.data['id']}",
        {"status": Course.Status.PUBLISHED},
        format="json",
    )
    assert published.status_code == 200, published.data
    return published.data, lesson.data


def test_course_enrollment_progress_and_bookmark_are_private(phase2):
    admin = client_for(phase2["reviewer"])
    student = client_for(phase2["student"])
    course, lesson = create_published_course(
        admin, phase2["subject"], phase2["version"]
    )
    assert student.get(f"/api/v1/courses/{course['id']}/lessons").status_code == 200
    enrolled = student.post(
        "/api/v1/course-enrollments",
        {"course": course["id"]},
        format="json",
    )
    assert enrolled.status_code == 201, enrolled.data
    duplicate = student.post(
        "/api/v1/course-enrollments",
        {"course": course["id"]},
        format="json",
    )
    assert duplicate.data["id"] == enrolled.data["id"]
    enrollment_id = enrolled.data["id"]
    progress = student.post(
        f"/api/v1/course-enrollments/{enrollment_id}/progress",
        {
            "lesson": lesson["id"],
            "completed": True,
            "bookmarked": True,
        },
        format="json",
    )
    assert progress.status_code == 200, progress.data
    assert progress.data["enrollment"]["progress_percent"] == 100
    assert progress.data["enrollment"]["status"] == CourseEnrollment.Status.COMPLETED
    overview = student.get(f"/api/v1/course-enrollments/{enrollment_id}/progress")
    assert overview.data["lessons"][0]["bookmarked"] is True
    assert overview.data["lessons"][0]["completed"] is True
    assert (
        client_for(phase2["author"])
        .get(f"/api/v1/course-enrollments/{enrollment_id}")
        .status_code
        == 404
    )


def test_course_publish_requires_lessons_and_student_cannot_admin(phase2):
    admin = client_for(phase2["reviewer"])
    course = admin.post(
        "/api/v1/admin/courses",
        {
            "subject": str(phase2["subject"].pk),
            "title": "Empty course",
            "slug": "empty-course",
            "status": Course.Status.DRAFT,
        },
        format="json",
    )
    assert course.status_code == 201
    invalid_publish = admin.patch(
        f"/api/v1/admin/courses/{course.data['id']}",
        {"status": Course.Status.PUBLISHED},
        format="json",
    )
    assert invalid_publish.status_code == 400
    assert client_for(phase2["student"]).get("/api/v1/admin/courses").status_code == 403
    assert (
        client_for(phase2["student"])
        .post(
            "/api/v1/course-enrollments",
            {"course": course.data["id"]},
            format="json",
        )
        .status_code
        == 400
    )
