import json
from datetime import timedelta
from uuid import uuid4

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import Qualification
from ai_providers.adapters import Event, ProviderError
from ai_providers.models import TaskRoute
from prompts.models import PromptTemplate, PromptVersion
from reporting.models import IntelligenceReport, Notification
from reporting.notifications import generate_learning_reminders
from subscriptions.models import CreditTransaction
from usage.models import UsageAttempt

pytestmark = pytest.mark.django_db


def client_for(user):
    client = APIClient()
    client.force_authenticate(user)
    return client


def qualification(**changes):
    return {
        "degree": "B.Tech",
        "institution": "Sample University",
        "field_of_study": "Computer Science",
        "department": "Engineering",
        "start_year": 2020,
        "end_year": 2024,
        "status": "completed",
        **changes,
    }


@pytest.fixture
def intelligence(phase2, settings):
    settings.SUBSCRIPTIONS_ENFORCED = False
    for task in ["profile", "recommendation"]:
        template = PromptTemplate.objects.create(task=task, name=task)
        version = PromptVersion.objects.create(
            template=template,
            number=1,
            author=phase2["author"],
            reviewer=phase2["reviewer"],
            status="published",
            instructions="Analyze in $language at $level: $context",
            variables=["context", "language", "level"],
            tested_at=timezone.now(),
            published_at=timezone.now(),
        )
        version.tested_fingerprint = version.fingerprint()
        version.save()
        template.active_version = version
        template.save()
        TaskRoute.objects.create(task=task, model=phase2["model"], priority=1)
    phase2["scripts"][phase2["model"].model_id] = [
        Event(
            "delta",
            json.dumps(
                {
                    "summary": "Your learning profile is still developing.",
                    "observations": [
                        {
                            "text": "English is your selected learning language.",
                            "evidence_refs": ["profile.preferred_language"],
                        }
                    ],
                    "suggestions": [
                        {
                            "text": "Set a concrete learning goal.",
                            "evidence_refs": ["profile.ai_experience"],
                        }
                    ],
                    "recommended_priority_ids": [],
                }
            ),
        ),
        Event("done", input_tokens=10, output_tokens=20),
    ]
    return phase2


def test_qualification_crud_primary_sync_and_owner_isolation(academy_users):
    user, other = academy_users["student"], academy_users["author"]
    client = client_for(user)
    first = client.post("/api/v1/me/qualifications", qualification(), format="json")
    assert first.status_code == 201, first.data
    assert first.data["is_primary"] is True
    second = client.post(
        "/api/v1/me/qualifications",
        qualification(
            degree="M.Tech", start_year=2025, end_year=2027, status="in_progress"
        ),
        format="json",
    )
    assert second.status_code == 201 and second.data["is_primary"] is False
    url = f"/api/v1/me/qualifications/{second.data['id']}"
    assert client_for(other).get(url).status_code == 404
    assert client_for(other).patch(url, {"grade": "A"}).status_code == 404
    assert client_for(other).delete(url).status_code == 404
    assert client.patch(url, {"is_primary": True}, format="json").status_code == 200
    profile = client.get("/api/v1/me").data
    assert len(profile["qualifications"]) == 2
    assert profile["profile"]["qualification"] == "M.Tech"
    assert Qualification.objects.filter(owner=user, is_primary=True).count() == 1
    assert client.patch(url, {"is_primary": False}, format="json").status_code == 400
    assert (
        client.patch(
            "/api/v1/me/preferences", {"institution": "Updated University"}
        ).status_code
        == 200
    )
    assert client.get(url).data["institution"] == "Updated University"
    assert client.patch("/api/v1/me/preferences", {"course": ""}).status_code == 400
    assert client.get("/api/v1/me").data["profile"]["course"] == "Computer Science"
    assert client.delete(url).status_code == 204
    assert client.get("/api/v1/me").data["profile"]["qualification"] == "B.Tech"
    assert (
        client.delete(f"/api/v1/me/qualifications/{first.data['id']}").status_code
        == 204
    )
    assert client.get("/api/v1/me").data["profile"]["qualification"] == ""


@pytest.mark.parametrize(
    "changes",
    [
        {"start_year": 1800},
        {"start_year": 2099},
        {"end_year": 2019},
        {"end_year": None},
        {"end_year": 2099},
        {"end_year": 2027},
        {"degree": ""},
        {"institution": "x" * 201},
        {"status": "invalid"},
    ],
)
def test_qualification_rejects_invalid_academic_history(academy_users, changes):
    response = client_for(academy_users["student"]).post(
        "/api/v1/me/qualifications", qualification(**changes), format="json"
    )
    assert response.status_code == 400, response.data
    assert not Qualification.objects.exists()


def test_profile_completeness_and_suggestions_have_explainable_scores(academy_users):
    client = client_for(academy_users["student"])
    first = client.get("/api/v1/me/profile-completeness")
    assert first.status_code == 200
    assert "institution" in first.data["missing_fields"]
    assert first.data["percent"] == round(
        first.data["completed_fields"] * 100 / first.data["total_fields"]
    )
    assert (
        client.patch(
            "/api/v1/me/preferences",
            {"institution": "University", "course": "AI", "qualification": "BCA"},
        ).status_code
        == 200
    )
    updated = client.get("/api/v1/me/profile-completeness").data
    assert updated["percent"] > first.data["percent"]
    assert "institution" not in updated["missing_fields"]
    assert {row["field"] for row in updated["suggestions"]} == set(
        updated["missing_fields"]
    )


@pytest.mark.parametrize(
    "endpoint", ["/me/profile-analysis", "/dashboard/personalization"]
)
def test_ai_analysis_is_durable_idempotent_private_and_accounted(
    intelligence, endpoint
):
    client = client_for(intelligence["student"])
    key = str(uuid4())
    response = client.post("/api/v1" + endpoint, {"request_id": key}, format="json")
    assert response.status_code == 200, response.data
    assert response.data["state"] == "completed" and response.data["is_current"] is True
    assert response.data["result"]["ai_generated"] is True
    assert UsageAttempt.objects.count() == 1
    assert len(intelligence["calls"]) == 1
    assert client.post("/api/v1" + endpoint, {"request_id": key}).status_code == 200
    second_key = str(uuid4())
    assert (
        client.post("/api/v1" + endpoint, {"request_id": second_key}).status_code == 200
    )
    assert len(intelligence["calls"]) == 1
    assert CreditTransaction.objects.filter(kind="consume").count() == 1
    assert client.get("/api/v1" + endpoint).data["available"] is True
    status = "/api/v1/intelligence-reports/" + key
    assert client.get(status).status_code == 200
    assert client_for(intelligence["author"]).get(status).status_code == 404
    opposite = (
        "/dashboard/personalization"
        if endpoint.startswith("/me")
        else "/me/profile-analysis"
    )
    assert client.post("/api/v1" + opposite, {"request_id": key}).status_code == 409
    assert (
        client.patch(
            "/api/v1/me/preferences", {"learning_goal": "Build reliable AI tools"}
        ).status_code
        == 200
    )
    assert client.get("/api/v1" + endpoint).data["available"] is False
    assert client.get(status).data["is_current"] is False


@pytest.mark.parametrize(
    "failure", ["invalid_json", "unknown_evidence", "unknown_priority", "provider"]
)
def test_failed_ai_output_is_not_published_and_credits_are_refunded(
    intelligence, failure
):
    script = intelligence["scripts"][intelligence["model"].model_id]
    payload = json.loads(script[0].text)
    if failure == "unknown_evidence":
        payload["observations"][0]["evidence_refs"] = ["qualification:invented"]
    if failure == "unknown_priority":
        payload["recommended_priority_ids"] = ["task:another-users-task"]
    intelligence["scripts"][intelligence["model"].model_id] = (
        [ProviderError("provider_unavailable")]
        if failure == "provider"
        else [
            Event(
                "delta",
                "broken json" if failure == "invalid_json" else json.dumps(payload),
            ),
            Event("done", input_tokens=10, output_tokens=20),
        ]
    )
    client = client_for(intelligence["student"])
    response = client.post("/api/v1/me/profile-analysis", {"request_id": str(uuid4())})
    assert response.status_code in [400, 503], response.data
    report = IntelligenceReport.objects.get()
    assert report.state == "failed" and report.result == {}
    assert CreditTransaction.objects.filter(kind="consume").count() == 1
    assert CreditTransaction.objects.filter(kind="refund").count() == 1
    assert client.get("/api/v1/me/profile-analysis").data["available"] is False


def test_missing_ai_configuration_does_not_charge_or_fake_analysis(
    academy_users, settings
):
    settings.AI_PROVIDER_KEYS = {}
    client = client_for(academy_users["student"])
    available = client.get("/api/v1/me/profile-analysis")
    assert (
        available.data["configuration_ready"] is False
        and available.data["available"] is False
    )
    assert (
        client.post(
            "/api/v1/me/profile-analysis", {"request_id": str(uuid4())}
        ).status_code
        == 503
    )
    assert (
        not CreditTransaction.objects.exists()
        and not IntelligenceReport.objects.exists()
    )
    dashboard = client.get("/api/v1/dashboard")
    assert dashboard.status_code == 200
    assert dashboard.data["ai_personalization"]["available"] is False
    assert dashboard.data["insights"]["profile_completeness"]["percent"] > 0


def test_ai_no_credentials_with_valid_routes_and_enforced_entitlements(
    intelligence, settings
):
    client = client_for(intelligence["student"])
    settings.AI_PROVIDER_KEYS = {}
    assert (
        client.post(
            "/api/v1/me/profile-analysis", {"request_id": str(uuid4())}
        ).status_code
        == 503
    )
    assert not CreditTransaction.objects.exists()
    settings.AI_PROVIDER_KEYS = {"openai": "test-only"}
    settings.SUBSCRIPTIONS_ENFORCED = True
    assert (
        client.post(
            "/api/v1/me/profile-analysis", {"request_id": str(uuid4())}
        ).status_code
        == 403
    )
    assert not IntelligenceReport.objects.exists()


def test_expired_analyses_are_recovered_and_refunded_once(intelligence):
    from reporting.intelligence import recover_reports, snapshot
    from subscriptions.services import consume

    user = intelligence["student"]
    key = uuid4()
    consume(user, "profile_analysis", key)
    report = IntelligenceReport.objects.create(
        owner=user,
        kind="profile",
        request_id=key,
        input_hash=snapshot(user, "profile")[0],
        valid_on=timezone.localdate(),
        deadline=timezone.now() - timedelta(seconds=1),
    )
    assert recover_reports(user) == 1
    assert recover_reports(user) == 0
    report.refresh_from_db()
    assert report.state == "failed" and report.error_code == "generation_expired"
    assert CreditTransaction.objects.filter(kind="refund").count() == 1


def test_daily_learning_reminders_are_limited_private_and_expire(academy_users):
    assert generate_learning_reminders() >= 1
    first_count = Notification.objects.count()
    assert generate_learning_reminders() == 0
    assert Notification.objects.count() == first_count
    client = client_for(academy_users["student"])
    notices = client.get("/api/v1/notifications?kind=learning").data["results"]
    assert len(notices) == 1
    assert notices[0]["title"] == "Complete your academic profile"
    Notification.objects.filter(owner=academy_users["student"]).update(
        expires_at=timezone.now() - timedelta(seconds=1)
    )
    assert client.get("/api/v1/notifications?kind=learning").data["count"] == 0


@pytest.mark.parametrize(
    "path",
    [
        "/me/qualifications",
        "/me/profile-completeness",
        "/me/profile-analysis",
        "/dashboard/personalization",
        "/dashboard/insights",
    ],
)
def test_phase_two_endpoints_require_authentication(path):
    assert APIClient().get("/api/v1" + path).status_code == 401


def test_insights_priorities_activity_and_performance_use_owned_evidence(academy_users):
    from assessments.models import Assessment, Attempt
    from student_tools.models import AcademicEvent, StudyPlan, StudyTask

    user = academy_users["student"]
    today = timezone.localdate()
    now = timezone.now()
    plan = StudyPlan.objects.create(
        owner=user,
        title="Study",
        goal="Learn AI",
        starts_on=today - timedelta(days=5),
        ends_on=today + timedelta(days=10),
    )
    overdue = StudyTask.objects.create(
        plan=plan, title="Overdue revision", scheduled_on=today - timedelta(days=1)
    )
    StudyTask.objects.create(
        plan=plan,
        title="Completed work",
        status="completed",
        completed_at=now,
        scheduled_on=today,
    )
    exam = AcademicEvent.objects.create(
        owner=user,
        title="Exam",
        kind="exam",
        starts_at=now + timedelta(hours=2),
        ends_at=now + timedelta(hours=3),
    )
    assessment = Assessment.objects.create(
        owner=user, title="Test", kind="quiz", duration_seconds=60
    )
    for days, correct in [(1, True), (8, False)]:
        Attempt.objects.create(
            owner=user,
            assessment=assessment,
            state="submitted",
            request_id=uuid4(),
            deadline=now,
            submitted_at=now - timedelta(days=days),
            questions=[],
            result={
                "questions": [
                    {"correct": correct, "topic_id": None, "subject_id": None}
                    for _ in range(3)
                ]
            },
        )
    client = client_for(user)
    response = client.get("/api/v1/dashboard/insights")
    assert response.status_code == 200, response.data
    data = response.data
    assert data["priorities"][0]["id"] == f"event:{exam.pk}"
    assert data["priorities"][1]["id"] == f"task:{overdue.pk}"
    assert data["activity"]["totals"]["study_tasks"] == 1
    assert data["activity"]["totals"]["assessments"] == 2
    assert len(data["activity"]["days"]) == 30
    assert data["performance"]["evidence_status"] == "sufficient"
    assert data["performance"]["accuracy_change_percentage_points"] == 100
    outsider = (
        client_for(academy_users["author"]).get("/api/v1/dashboard/insights").data
    )
    assert outsider["activity"]["totals"]["assessments"] == 0
    assert not any(
        row["kind"] in ["calendar", "study_task"] for row in outsider["priorities"]
    )
    assert outsider["performance"]["accuracy_change_percentage_points"] is None


def test_ai_rejects_result_if_profile_changes_during_generation(
    intelligence, monkeypatch
):
    from accounts.models import StudentProfile

    def generate(*args):
        StudentProfile.objects.filter(user=intelligence["student"]).update(
            learning_goal="Changed during analysis"
        )
        return intelligence["scripts"][intelligence["model"].model_id][0].text

    monkeypatch.setattr("reporting.intelligence.collect", generate)
    response = client_for(intelligence["student"]).post(
        "/api/v1/me/profile-analysis", {"request_id": str(uuid4())}
    )
    assert response.status_code == 409
    assert IntelligenceReport.objects.get().state == "failed"
    assert CreditTransaction.objects.filter(kind="refund").count() == 1


def test_ai_dashboard_personalization_never_displaces_urgent_work(intelligence):
    from student_tools.models import AcademicEvent

    now = timezone.now()
    exam = AcademicEvent.objects.create(
        owner=intelligence["student"],
        title="Imminent exam",
        kind="exam",
        starts_at=now + timedelta(hours=1),
        ends_at=now + timedelta(hours=2),
    )
    script = intelligence["scripts"][intelligence["model"].model_id]
    output = json.loads(script[0].text)
    output["recommended_priority_ids"] = ["profile:complete"]
    intelligence["scripts"][intelligence["model"].model_id] = [
        Event("delta", json.dumps(output)),
        script[1],
    ]
    client = client_for(intelligence["student"])
    assert (
        client.post(
            "/api/v1/dashboard/personalization", {"request_id": str(uuid4())}
        ).status_code
        == 200
    )
    dashboard = client.get("/api/v1/dashboard").data
    assert dashboard["ai_personalization"]["available"] is True
    assert dashboard["daily_recommendations"][0]["id"] == f"event:{exam.pk}"
    assert intelligence["student"].email not in intelligence["calls"][0][1]


@pytest.mark.django_db(transaction=True)
def test_primary_qualification_switches_serialize_by_owner(academy_users):
    from concurrent.futures import ThreadPoolExecutor

    from django.db import close_old_connections

    from accounts.profiles import save_qualification

    user = academy_users["student"]
    first = save_qualification(user, qualification())
    second = save_qualification(user, qualification(degree="M.Tech"))

    def switch(row):
        close_old_connections()
        try:
            return save_qualification(user, {"is_primary": True}, row).pk
        finally:
            close_old_connections()

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert len(list(pool.map(switch, [first, second]))) == 2
    primary = Qualification.objects.get(owner=user, is_primary=True)
    user.profile.refresh_from_db()
    assert user.profile.qualification == primary.degree


@pytest.mark.django_db(transaction=True)
def test_concurrent_same_evidence_analysis_does_not_double_charge(
    intelligence, monkeypatch
):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event as ThreadEvent

    from django.db import close_old_connections

    from ai_tutor.services import Conflict
    from reporting.intelligence import generate_analysis

    entered, release = ThreadEvent(), ThreadEvent()

    def generate(*args):
        entered.set()
        assert release.wait(timeout=10)
        return intelligence["scripts"][intelligence["model"].model_id][0].text

    monkeypatch.setattr("reporting.intelligence.collect", generate)

    def first_request():
        close_old_connections()
        try:
            return generate_analysis(intelligence["student"], "profile", uuid4())
        finally:
            close_old_connections()

    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(first_request)
        assert entered.wait(timeout=10)
        try:
            with pytest.raises(Conflict):
                generate_analysis(intelligence["student"], "profile", uuid4())
        finally:
            release.set()
        assert future.result(timeout=10).state == "completed"
    assert CreditTransaction.objects.filter(kind="consume").count() == 1
