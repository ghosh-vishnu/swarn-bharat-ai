import json
import uuid
from datetime import timedelta
from unittest.mock import Mock

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from ai_providers.models import TaskRoute
from careers.models import (
    CareerCategory,
    CareerRole,
    Industry,
    IndustrySkill,
    IndustryTrend,
    RoleSkillMapping,
)
from communication.models import (
    CommunicationAssessment,
    CommunicationExercise,
)
from communication.services import validate_result
from prompts.models import PromptTemplate, PromptVersion
from student_tools.models import (
    AcademicEvent,
    Flashcard,
    FlashcardDeck,
    FlashcardReview,
    StudySession,
)
from subscriptions.models import CreditTransaction

pytestmark = pytest.mark.django_db


def api(user):
    client = APIClient()
    client.force_authenticate(user)
    return client


def post(client, path, data):
    return client.post("/api/v1/" + path, data, format="json")


def payload(response, status=200):
    assert response.status_code == status, response.content
    return response.json()["data"]


@pytest.fixture
def catalogue():
    category = CareerCategory.objects.create(name="Engineering", is_active=True)
    industry = Industry.objects.create(name="Software", is_active=True)
    role = CareerRole.objects.create(
        name="Backend Developer",
        category=category,
        industry=industry,
        is_active=True,
        education_requirements="Relevant degree or demonstrated experience",
    )
    skill = IndustrySkill.objects.create(name="Python", is_active=True)
    mapping = RoleSkillMapping.objects.create(
        role=role, skill=skill, required_level="intermediate", importance=4
    )
    return category, industry, role, skill, mapping


def test_catalogue_permissions_visibility_and_skills(academy_users, catalogue):
    _category, industry, role, _skill, _mapping = catalogue
    student, admin = api(academy_users["student"]), api(academy_users["admin"])
    assert post(student, "industries", {"name": "Forged"}).status_code == 403
    draft = payload(post(admin, "industries", {"name": "Private draft"}), 201)
    assert student.get("/api/v1/industries/" + draft["id"]).status_code == 404
    data = payload(student.get(f"/api/v1/career-roles/{role.pk}/skills"))
    assert data["results"][0]["skill_name"] == "Python"
    assert data["results"][0]["required_level"] == "intermediate"
    industry.is_active = False
    industry.save()
    assert student.get(f"/api/v1/career-roles/{role.pk}").status_code == 404
    assert payload(student.get("/api/v1/role-skill-mappings"))["count"] == 0
    assert payload(admin.get("/api/v1/role-skill-mappings"))["count"] == 1


def test_catalogue_validation_and_audit(academy_users, catalogue):
    category, industry, role, skill, _mapping = catalogue
    admin = api(academy_users["admin"])
    assert (
        post(
            admin,
            "role-skill-mappings",
            {
                "role": str(role.pk),
                "skill": str(skill.pk),
                "importance": 6,
                "required_level": "advanced",
            },
        ).status_code
        == 400
    )
    assert (
        post(
            admin,
            "role-skill-mappings",
            {
                "role": str(role.pk),
                "skill": str(skill.pk),
                "required_level": "advanced",
            },
        ).status_code
        == 400
    )
    category.is_active = False
    category.save()
    assert (
        post(
            admin,
            "career-roles",
            {
                "name": "Data engineer",
                "category": str(category.pk),
                "industry": str(industry.pk),
                "is_active": True,
            },
        ).status_code
        == 400
    )
    row = payload(
        post(
            admin,
            "industry-skills",
            {"name": "PostgreSQL", "kind": "technology", "is_active": True},
        ),
        201,
    )
    response = admin.patch(
        "/api/v1/industry-skills/" + row["id"],
        {"description": "Relational database"},
        format="json",
    )
    assert payload(response)["description"] == "Relational database"
    from reporting.models import AuditEvent

    assert AuditEvent.objects.filter(
        object_id=row["id"], action="catalogue.update"
    ).exists()
    assert admin.get("/api/v1/career-roles?industry=invalid").status_code == 400


def test_industry_trends_citations_freshness_and_hierarchy(academy_users, catalogue):
    _category, industry, role, skill, _mapping = catalogue
    student, admin = api(academy_users["student"]), api(academy_users["admin"])
    today = timezone.localdate()
    data = {
        "industry": str(industry.pk),
        "role": str(role.pk),
        "skill": str(skill.pk),
        "title": "Python demand observation",
        "summary": "Manually reviewed source evidence.",
        "source_url": "https://example.org/report",
        "source_name": "Example report",
        "observed_on": today.isoformat(),
        "expires_on": (today + timedelta(days=30)).isoformat(),
        "region": "India",
        "direction": "rising",
        "is_active": True,
    }
    trend = payload(post(admin, "industry/trends", data), 201)
    assert (
        payload(student.get("/api/v1/industry/trends"))["results"][0]["source_url"]
        == data["source_url"]
    )
    assert (
        post(
            admin,
            "industry/trends",
            {**data, "observed_on": (today + timedelta(days=1)).isoformat()},
        ).status_code
        == 400
    )
    other = Industry.objects.create(name="Manufacturing", is_active=True)
    assert (
        post(admin, "industry/trends", {**data, "industry": str(other.pk)}).status_code
        == 400
    )
    IndustryTrend.objects.filter(pk=trend["id"]).update(
        expires_on=today - timedelta(days=1), observed_on=today - timedelta(days=3)
    )
    assert payload(student.get("/api/v1/industry/trends"))["count"] == 0


def test_career_interests_private_and_retry_safe(academy_users, catalogue):
    role = catalogue[2]
    student, other = api(academy_users["student"]), api(academy_users["author"])
    first = payload(post(student, "career-interests", {"role": str(role.pk)}), 201)
    again = payload(post(student, "career-interests", {"role": str(role.pk)}), 201)
    assert again["id"] == first["id"]
    assert other.get("/api/v1/career-interests/" + first["id"]).status_code == 404
    assert student.delete("/api/v1/career-interests/" + first["id"]).status_code == 204


def session_data(**overrides):
    end = timezone.now() - timedelta(minutes=1)
    return {
        "request_id": str(uuid.uuid4()),
        "starts_at": (end - timedelta(minutes=30)).isoformat(),
        "ends_at": end.isoformat(),
        **overrides,
    }


def test_study_sessions_replay_conflict_overlap_and_privacy(academy_users):
    student, other = api(academy_users["student"]), api(academy_users["author"])
    data = session_data()
    first = payload(post(student, "study-sessions", data), 201)
    assert first["duration_seconds"] == 1800
    assert payload(post(student, "study-sessions", data))["id"] == first["id"]
    assert (
        post(student, "study-sessions", {**data, "notes": "changed"}).status_code == 409
    )
    assert (
        post(
            student, "study-sessions", {**data, "request_id": str(uuid.uuid4())}
        ).status_code
        == 409
    )
    assert other.get("/api/v1/study-sessions/" + first["id"]).status_code == 404
    assert (
        post(
            other, "study-sessions", {**data, "request_id": str(uuid.uuid4())}
        ).status_code
        == 201
    )
    assert (
        student.patch(
            "/api/v1/study-sessions/" + first["id"],
            {"duration_seconds": 90000},
            format="json",
        ).status_code
        == 405
    )


def test_session_validation_subject_and_event_isolation(phase2):
    student = api(phase2["student"])
    assert (
        post(
            student,
            "study-sessions",
            session_data(ends_at=(timezone.now() + timedelta(days=1)).isoformat()),
        ).status_code
        == 400
    )
    end = timezone.now() - timedelta(minutes=1)
    assert (
        post(
            student,
            "study-sessions",
            session_data(
                starts_at=(end - timedelta(hours=13)).isoformat(),
                ends_at=end.isoformat(),
            ),
        ).status_code
        == 400
    )
    assert (
        post(
            student,
            "study-sessions",
            session_data(
                starts_at=end.isoformat(),
                ends_at=(end + timedelta(milliseconds=100)).isoformat(),
            ),
        ).status_code
        == 400
    )
    event = AcademicEvent.objects.create(
        owner=phase2["author"],
        title="Private event",
        kind="study_session",
        starts_at=end - timedelta(hours=1),
        ends_at=end,
    )
    assert (
        post(student, "study-sessions", session_data(event=str(event.pk))).status_code
        == 400
    )
    row = payload(
        post(student, "study-sessions", session_data(topic=str(phase2["topic"].pk))),
        201,
    )
    assert row["subject"] == str(phase2["subject"].pk)


def test_daily_weekly_goals_and_progress(academy_users):
    student = api(academy_users["student"])
    today = timezone.localdate()
    monday = today - timedelta(days=today.weekday())
    daily = {"period": "daily", "starts_on": today.isoformat(), "target_minutes": 20}
    row = payload(post(student, "productivity-goals", daily), 201)
    assert post(student, "productivity-goals", daily).status_code == 409
    assert (
        post(
            student, "productivity-goals", {**daily, "target_minutes": 721}
        ).status_code
        == 400
    )
    assert (
        post(
            student,
            "productivity-goals",
            {
                "period": "weekly",
                "starts_on": (monday + timedelta(days=1)).isoformat(),
                "target_minutes": 100,
            },
        ).status_code
        == 400
    )
    assert (
        post(
            student,
            "productivity-goals",
            {
                "period": "weekly",
                "starts_on": monday.isoformat(),
                "target_minutes": 100,
            },
        ).status_code
        == 201
    )
    assert (
        api(academy_users["author"])
        .get("/api/v1/productivity-goals/" + row["id"])
        .status_code
        == 404
    )
    summary = payload(student.get("/api/v1/study-sessions/summary"))
    assert len(summary["goals"]) == 2 and not summary["goals"][0]["achieved"]


def test_midnight_time_split_and_analytics(academy_users):
    from student_tools.productivity import productivity

    user = academy_users["student"]
    today = timezone.localdate() - timedelta(days=1)
    midnight = timezone.make_aware(
        timezone.datetime.combine(today, timezone.datetime.min.time())
    )
    StudySession.objects.create(
        owner=user,
        request_id=uuid.uuid4(),
        payload_hash="x",
        starts_at=midnight - timedelta(minutes=10),
        ends_at=midnight + timedelta(minutes=20),
        duration_seconds=1800,
    )
    summary = productivity(user)
    assert sum(item["seconds"] for item in summary["days"]) == 1800
    assert sorted(item["seconds"] for item in summary["days"]) == [600, 1200]
    data = payload(api(user).get("/api/v1/progress"))
    assert data["outcomes"]["method"] == "learning_evidence_v1"
    assert data["outcomes"]["accuracy_change_percentage_points"] is None
    assert data["outcomes"]["course_outcomes"] == []


def test_reminders_existing_workflow_deduplicates_and_hides_changed_events(
    academy_users,
):
    from reporting.notifications import generate_reminders, visible_notifications

    user = academy_users["student"]
    now = timezone.now()
    event = AcademicEvent.objects.create(
        owner=user,
        title="Exam",
        kind="exam",
        starts_at=now + timedelta(hours=1),
        ends_at=now + timedelta(hours=2),
    )
    generate_reminders(now)
    generate_reminders(now)
    assert visible_notifications(user).filter(event=event).count() == 1
    event.completed = True
    event.save()
    assert not visible_notifications(user).filter(event=event).exists()


@pytest.fixture
def coach(phase2, settings):
    settings.SUBSCRIPTIONS_ENFORCED = False
    template = PromptTemplate.objects.create(
        task="communication", name="Communication coach"
    )
    version = PromptVersion.objects.create(
        template=template,
        number=1,
        status="published",
        author=phase2["author"],
        reviewer=phase2["reviewer"],
        instructions="Coach at $level in $language. Student text: $context",
        variables=["level", "language", "context"],
        tested_at=timezone.now(),
        published_at=timezone.now(),
    )
    version.tested_fingerprint = version.fingerprint()
    version.save()
    template.active_version = version
    template.save()
    TaskRoute.objects.create(task="communication", model=phase2["model"], priority=1)
    return phase2


def practice(client, **overrides):
    data = {
        "request_id": str(uuid.uuid4()),
        "category": "writing",
        "prompt": "Introduce yourself professionally.",
        "response": "I develop useful educational software.",
        "self_rating": 3,
        **overrides,
    }
    return payload(post(client, "communication/practices", data), 201)


def good_feedback():
    return {
        "scores": {
            "grammar": 4,
            "vocabulary": 3,
            "clarity": 4,
            "structure": 3,
            "relevance": 5,
        },
        "strengths": ["Clear purpose."],
        "improvements": ["Add a concrete example."],
        "revised_response": "I build educational software that helps students practise.",
        "exercises": ["Write a two-sentence professional introduction."],
    }


def test_practice_exercises_snapshots_and_privacy(academy_users):
    user = academy_users["student"]
    student = api(user)
    exercise = CommunicationExercise.objects.create(
        title="Vocabulary",
        category="vocabulary",
        prompt="Use reliable in a sentence.",
        is_active=True,
    )
    data = {
        "request_id": str(uuid.uuid4()),
        "category": "vocabulary",
        "exercise": str(exercise.pk),
        "response": "The service is reliable.",
    }
    first = payload(post(student, "communication/practices", data), 201)
    assert first["prompt"] == exercise.prompt
    assert payload(post(student, "communication/practices", data))["id"] == first["id"]
    assert (
        post(
            student, "communication/practices", {**data, "response": "changed"}
        ).status_code
        == 409
    )
    assert (
        api(academy_users["author"])
        .get("/api/v1/communication/practices/" + first["id"])
        .status_code
        == 404
    )
    assert (
        post(
            student, "communication/practices", {**data, "category": "grammar"}
        ).status_code
        == 400
    )
    assert post(student, "communication/history", data).status_code == 405


def test_ai_assessment_schema_replay_and_metering(coach, monkeypatch):
    student = api(coach["student"])
    row = practice(student)
    mocked = Mock(return_value=json.dumps(good_feedback()))
    monkeypatch.setattr("communication.services.collect", mocked)
    data = {"request_id": str(uuid.uuid4()), "practice_id": row["id"]}
    result = payload(post(student, "communication/assessments", data))
    assert result["state"] == "completed"
    assert result["result"]["overall_percent"] == 76
    assert result["result"]["verified"] is False
    assert (
        payload(post(student, "communication/assessments", data))["id"] == result["id"]
    )
    assert mocked.call_count == 1
    assert mocked.call_args.kwargs["expected_prompt_id"]
    assert (
        CreditTransaction.objects.filter(
            user=coach["student"], feature="communication_assess", kind="consume"
        ).count()
        == 1
    )
    assert (
        api(coach["author"])
        .get("/api/v1/communication/assessments/" + result["id"])
        .status_code
        == 404
    )
    another = practice(student)
    assert (
        post(
            student, "communication/assessments", {**data, "practice_id": another["id"]}
        ).status_code
        == 409
    )


def test_malformed_ai_refund_and_replay_no_recharge(coach, monkeypatch):
    student = api(coach["student"])
    row = practice(student)
    monkeypatch.setattr("communication.services.collect", Mock(return_value="not json"))
    data = {"request_id": str(uuid.uuid4()), "practice_id": row["id"]}
    assert post(student, "communication/assessments", data).status_code == 400
    result = payload(post(student, "communication/assessments", data))
    assert result["state"] == "failed"
    assert (
        CreditTransaction.objects.filter(
            user=coach["student"], feature="communication_assess", kind="refund"
        ).count()
        == 1
    )
    assert (
        CreditTransaction.objects.filter(
            user=coach["student"], feature="communication_assess", kind="consume"
        ).count()
        == 1
    )


def test_assessment_timeout_recovery_and_private_practice(coach, monkeypatch):
    from communication.tasks import recover_assessments

    student = api(coach["student"])
    private = practice(api(coach["author"]))
    assert (
        post(
            student,
            "communication/assessments",
            {"request_id": str(uuid.uuid4()), "practice_id": private["id"]},
        ).status_code
        == 404
    )
    row = CommunicationAssessment.objects.create(
        owner=coach["student"],
        practice_id=practice(student)["id"],
        request_id=uuid.uuid4(),
        payload_hash="x",
        deadline=timezone.now() - timedelta(seconds=1),
    )
    recover_assessments()
    recover_assessments()
    row.refresh_from_db()
    assert row.state == "failed" and row.error_code == "assessment_expired"


@pytest.mark.parametrize(
    "change",
    [
        {"scores": {"grammar": 99}},
        {"strengths": []},
        {"exercises": ["x" * 2001]},
        {"revised_response": ""},
        {
            "scores": {
                "grammar": True,
                "vocabulary": 3,
                "clarity": 4,
                "structure": 3,
                "relevance": 5,
            }
        },
    ],
)
def test_ai_feedback_rejects_invalid_dimensions(change):
    from rest_framework.exceptions import ValidationError

    with pytest.raises(ValidationError):
        validate_result(json.dumps({**good_feedback(), **change}))


def test_no_model_configuration_no_charge(academy_users, settings):
    settings.SUBSCRIPTIONS_ENFORCED = False
    student = api(academy_users["student"])
    row = practice(student)
    assert (
        post(
            student,
            "communication/assessments",
            {"request_id": str(uuid.uuid4()), "practice_id": row["id"]},
        ).status_code
        == 503
    )
    assert not CommunicationAssessment.objects.exists()
    assert not CreditTransaction.objects.filter(feature="communication_assess").exists()


def test_interview_approved_snapshots_answers_and_completion(academy_users):
    student, admin = api(academy_users["student"]), api(academy_users["admin"])
    exercise = payload(
        post(
            admin,
            "communication/exercises",
            {
                "title": "Introduction",
                "prompt": "Tell us about a project.",
                "category": "interview",
                "is_active": True,
            },
        ),
        201,
    )
    data = {"request_id": str(uuid.uuid4()), "question_count": 1}
    session = payload(post(student, "interview/sessions", data), 201)
    assert payload(post(student, "interview/sessions", data))["id"] == session["id"]
    assert (
        post(student, "interview/sessions", {**data, "question_count": 2}).status_code
        == 409
    )
    assert (
        post(
            student,
            "interview/sessions",
            {"request_id": str(uuid.uuid4()), "question_count": 2},
        ).status_code
        == 400
    )
    CommunicationExercise.objects.filter(pk=exercise["id"]).update(prompt="Changed")
    saved = payload(student.get("/api/v1/interview/sessions/" + session["id"]))
    assert saved["questions"][0]["prompt"] == "Tell us about a project."
    answer = {
        "position": 0,
        "response": "I built an educational platform.",
        "self_rating": 4,
    }
    result = payload(
        post(student, f"interview/sessions/{session['id']}/responses", answer), 201
    )
    assert result["state"] == "completed"
    assert result["completed_at"]
    assert len(result["answers"]) == 1
    assert (
        payload(post(student, f"interview/sessions/{session['id']}/responses", answer))[
            "state"
        ]
        == "completed"
    )
    assert (
        post(
            student,
            f"interview/sessions/{session['id']}/responses",
            {**answer, "response": "changed"},
        ).status_code
        == 409
    )
    assert (
        api(academy_users["author"])
        .get("/api/v1/interview/sessions/" + session["id"])
        .status_code
        == 404
    )


def test_progress_revision_evidence_subject_scope(phase2):
    deck = FlashcardDeck.objects.create(
        owner=phase2["student"], title="Cards", subject=phase2["subject"]
    )
    card = Flashcard.objects.create(deck=deck, front="Q", back="A")
    FlashcardReview.objects.create(
        owner=phase2["student"],
        card=card,
        outcome="remembered",
        reviewed_at=timezone.now(),
    )
    result = payload(
        api(phase2["student"]).get(
            "/api/v1/progress?subject=" + str(phase2["subject"].pk)
        )
    )
    revision = result["outcomes"]["revision_last_30_days"]
    assert revision["total"] == 1 and revision["remembered"] == 1
    other = payload(api(phase2["author"]).get("/api/v1/progress"))
    assert other["outcomes"]["revision_last_30_days"]["total"] == 0


def test_course_outcomes_include_unstarted_lessons(phase2):
    from student_tools.models import (
        Course,
        CourseEnrollment,
        CourseLesson,
        LessonProgress,
    )

    course = Course.objects.create(
        subject=phase2["subject"],
        created_by=phase2["author"],
        title="Vectors",
        slug="vectors",
        status="published",
        outcomes=["Explain vectors"],
    )
    first = CourseLesson.objects.create(
        course=course,
        content_version=phase2["version"],
        title="First",
        outcomes=["Explain vectors"],
    )
    CourseLesson.objects.create(
        course=course,
        content_version=phase2["version"],
        title="Second",
        outcomes=["Explain vectors"],
    )
    enrollment = CourseEnrollment.objects.create(owner=phase2["student"], course=course)
    LessonProgress.objects.create(
        enrollment=enrollment, lesson=first, completed=True, completed_at=timezone.now()
    )
    result = payload(api(phase2["student"]).get("/api/v1/progress"))["outcomes"][
        "course_outcomes"
    ][0]
    assert result["completed_lessons"] == 1 and result["total_lessons"] == 2
    assert result["verified_mastery"] is False


def test_role_publication_and_stale_edit(academy_users, catalogue):
    category, industry, _role, skill, _mapping = catalogue
    admin = api(academy_users["admin"])
    draft = payload(
        post(
            admin,
            "career-roles",
            {
                "name": "Data analyst",
                "category": str(category.pk),
                "industry": str(industry.pk),
            },
        ),
        201,
    )
    path = "/api/v1/career-roles/" + draft["id"]
    assert admin.patch(path, {"is_active": True}, format="json").status_code == 400
    assert (
        post(
            admin,
            "role-skill-mappings",
            {"role": draft["id"], "skill": str(skill.pk), "required_level": "beginner"},
        ).status_code
        == 201
    )
    published = payload(
        admin.patch(
            path,
            {
                "is_active": True,
                "description": "Analyse data",
                "responsibilities": "Prepare reports",
                "education_requirements": "Relevant training",
                "expected_updated_at": draft["updated_at"],
            },
            format="json",
        )
    )
    assert published["is_active"] is True
    assert (
        admin.patch(
            path,
            {"name": "Stale update", "expected_updated_at": draft["updated_at"]},
            format="json",
        ).status_code
        == 409
    )


def test_assessment_final_access_fence_refunds(coach, monkeypatch):
    student = api(coach["student"])
    row = practice(student)

    def suspended(*args, **kwargs):
        from accounts.models import User

        User.objects.filter(pk=coach["student"].pk).update(status="suspended")
        return json.dumps(good_feedback())

    monkeypatch.setattr("communication.services.collect", suspended)
    assert (
        post(
            student,
            "communication/assessments",
            {"request_id": str(uuid.uuid4()), "practice_id": row["id"]},
        ).status_code
        == 409
    )
    assessment = CommunicationAssessment.objects.get(practice_id=row["id"])
    assert assessment.state == "failed" and assessment.result == {}
    assert (
        CreditTransaction.objects.filter(
            user=coach["student"], feature="communication_assess", kind="refund"
        ).count()
        == 1
    )


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("same_key", [True, False])
def test_concurrent_session_recording_is_serialized(academy_users, same_key):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from django.db import close_old_connections

    barrier = Barrier(2)
    user = academy_users["student"]
    data = session_data()

    def record(number):
        close_old_connections()
        try:
            body = dict(data)
            if not same_key and number:
                body["request_id"] = str(uuid.uuid4())
            barrier.wait(timeout=10)
            return post(api(user), "study-sessions", body).status_code
        finally:
            close_old_connections()

    with ThreadPoolExecutor(max_workers=2) as pool:
        statuses = sorted(pool.map(record, [0, 1]))
    assert statuses == ([200, 201] if same_key else [201, 409])
    assert StudySession.objects.filter(owner=user).count() == 1
