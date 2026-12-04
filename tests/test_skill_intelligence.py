import uuid
from datetime import timedelta

import pytest
from django.contrib.auth.models import Group
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import User
from careers.models import (
    CareerCategory,
    CareerRole,
    Industry,
    IndustrySkill,
    RoleSkillMapping,
)
from skills.models import (
    ReadinessPolicy,
    ReadinessScore,
    SkillAttempt,
    SkillEvidence,
    SkillGapReport,
    SkillRelationship,
)

pytestmark = pytest.mark.django_db


def api(user):
    client = APIClient()
    client.force_authenticate(user)
    return client


def post(client, path, data=None):
    return client.post("/api/v1/" + path, data or {}, format="json")


def data(response, status=200):
    assert response.status_code == status, response.content
    return response.json()["data"]


@pytest.fixture
def setup(academy_users, settings):
    settings.SUBSCRIPTIONS_ENFORCED = False
    users = academy_users
    second = User.objects.create_user(
        "second-admin@skills.example",
        "Strong-password1!",
        full_name="Second administrator",
    )
    second.groups.add(Group.objects.get(name="admin"))
    technical = IndustrySkill.objects.create(
        name="Python", dimension="technical", is_active=True
    )
    communication = IndustrySkill.objects.create(
        name="Professional writing", dimension="communication", is_active=True
    )
    category = CareerCategory.objects.create(name="Engineering", is_active=True)
    industry = Industry.objects.create(name="Software", is_active=True)
    role = CareerRole.objects.create(
        name="Backend developer", category=category, industry=industry, is_active=True
    )
    RoleSkillMapping.objects.create(
        role=role, skill=technical, required_level="intermediate", importance=3
    )
    RoleSkillMapping.objects.create(
        role=role, skill=communication, required_level="beginner", importance=1
    )
    author, reviewer = api(users["author"]), api(users["reviewer"])
    assessment = data(
        post(
            author,
            "skill-assessments",
            {
                "title": "Python fundamentals",
                "dimension": "technical",
                "duration_seconds": 600,
                "retry_after_seconds": 0,
                "max_attempts": 3,
            },
        ),
        201,
    )
    questions = []
    for position, weight in enumerate([1, 3]):
        questions.append(
            data(
                post(
                    author,
                    "admin/skill-questions",
                    {
                        "assessment": assessment["id"],
                        "skill": str(technical.pk),
                        "prompt": "Select the valid expression " + str(position),
                        "options": ["Correct", "Incorrect"],
                        "answer_index": 0,
                        "explanation": "The first option follows the stated rule.",
                        "position": position,
                        "weight": weight,
                    },
                ),
                201,
            )
        )
    assessment = data(author.get("/api/v1/skill-assessments/" + assessment["id"]))
    assessment = data(
        post(
            reviewer,
            "skill-assessments/" + assessment["id"] + "/publish",
            {"expected_updated_at": assessment["updated_at"]},
        )
    )
    policy = data(
        post(
            api(users["admin"]),
            "readiness-policies",
            {
                "name": "Educational readiness",
                "version": 1,
                "dimension_weights": {"technical": 70, "communication": 30},
                "level_thresholds": {
                    "beginner": 20,
                    "intermediate": 60,
                    "advanced": 85,
                },
                "minimum_items_per_skill": 2,
                "evidence_max_age_days": 30,
            },
        ),
        201,
    )
    policy = data(
        post(
            api(second),
            "readiness-policies/" + policy["id"] + "/approve",
            {"expected_updated_at": policy["updated_at"]},
        )
    )
    return {
        **users,
        "second_admin": second,
        "technical": technical,
        "communication": communication,
        "role": role,
        "assessment": assessment,
        "questions": questions,
        "policy": policy,
    }


def start(setup, key=None, user=None):
    return data(
        post(
            api(user or setup["student"]),
            "skill-assessments/" + setup["assessment"]["id"] + "/attempts",
            {"request_id": key or str(uuid.uuid4())},
        ),
        201,
    )


def submit(setup, attempt, correct=True):
    answers = [
        {"question_id": q["id"], "answer": 0 if correct else 1}
        for q in setup["questions"]
    ]
    return data(
        post(
            api(setup["student"]),
            "skill-attempts/" + attempt["id"] + "/submit",
            {"revision": attempt["revision"], "answers": answers},
        )
    )


def report_input(setup, **overrides):
    return {
        "request_id": str(uuid.uuid4()),
        "role_id": str(setup["role"].pk),
        "policy_id": setup["policy"]["id"],
        **overrides,
    }


def test_dedicated_assessment_answers_hidden_and_server_scoring(setup):
    student = api(setup["student"])
    attempt = start(setup)
    assert attempt["result"] == {}
    assert "answer_index" not in attempt["questions"][0]
    assert "explanation" not in attempt["questions"][0]
    assert student.get("/api/v1/admin/skill-questions").status_code == 403
    assert (
        student.get("/api/v1/skill-attempts/" + attempt["id"] + "/results").status_code
        == 409
    )
    body = {
        "revision": 1,
        "answers": [
            {"question_id": setup["questions"][0]["id"], "answer": 0},
            {"question_id": setup["questions"][1]["id"], "answer": 1},
        ],
    }
    result = data(post(student, "skill-attempts/" + attempt["id"] + "/submit", body))
    assert result["result"]["score_percent"] == 25
    assert result["result"]["skills"][0]["question_count"] == 2
    assert result["result"]["assurance"] == "objective_auto_scored_unproctored"
    assert SkillEvidence.objects.count() == 1
    assert (
        data(post(student, "skill-attempts/" + attempt["id"] + "/submit", body))[
            "result"
        ]
        == result["result"]
    )
    assert SkillEvidence.objects.count() == 1
    assert (
        post(
            student,
            "skill-attempts/" + attempt["id"] + "/submit",
            {**body, "answers": []},
        ).status_code
        == 409
    )
    assert (
        api(setup["author"]).get("/api/v1/skill-attempts/" + attempt["id"]).status_code
        == 404
    )


def test_attempt_autosave_revision_invalid_answers_and_replay(setup):
    student = api(setup["student"])
    key = str(uuid.uuid4())
    attempt = start(setup, key)
    assert start(setup, key)["id"] == attempt["id"]
    body = {
        "revision": 1,
        "answers": [{"question_id": setup["questions"][0]["id"], "answer": 0}],
    }
    path = "/api/v1/skill-attempts/" + attempt["id"] + "/responses"
    assert data(student.patch(path, body, format="json"))["revision"] == 2
    assert student.patch(path, body, format="json").status_code == 409
    assert (
        student.patch(
            path,
            {
                "revision": 2,
                "answers": [{"question_id": setup["questions"][1]["id"], "answer": 7}],
            },
            format="json",
        ).status_code
        == 400
    )
    assert (
        student.patch(
            path,
            {
                "revision": 2,
                "answers": [{"question_id": str(uuid.uuid4()), "answer": 0}],
            },
            format="json",
        ).status_code
        == 400
    )
    assert (
        student.patch(
            path,
            {"revision": 2, "answers": [body["answers"][0], body["answers"][0]]},
            format="json",
        ).status_code
        == 400
    )
    assert (
        post(
            student,
            "skill-assessments/" + setup["assessment"]["id"] + "/attempts",
            {"request_id": str(uuid.uuid4())},
        ).status_code
        == 409
    )


def test_expiry_never_accepts_late_answers_and_creates_evidence_once(setup):
    student = api(setup["student"])
    attempt = start(setup)
    SkillAttempt.objects.filter(pk=attempt["id"]).update(
        deadline=timezone.now() - timedelta(seconds=1)
    )
    result = submit(setup, attempt)
    assert (
        result["result"]["expired"] is True and result["result"]["score_percent"] == 0
    )
    assert result["result"]["late_answers_ignored"] is True
    assert (
        data(student.get("/api/v1/skill-attempts/" + attempt["id"] + "/results"))[
            "result"
        ]
        == result["result"]
    )
    assert SkillEvidence.objects.count() == 1


def test_assessment_review_and_question_immutability(setup):
    author = api(setup["author"])
    q = setup["questions"][0]
    assert (
        author.patch(
            "/api/v1/admin/skill-questions/" + q["id"],
            {"explanation": "Changed"},
            format="json",
        ).status_code
        == 403
    )
    assert (
        author.patch(
            "/api/v1/skill-assessments/" + setup["assessment"]["id"],
            {"title": "Changed"},
            format="json",
        ).status_code
        == 403
    )
    draft = data(
        post(author, "skill-assessments", {"title": "Draft", "dimension": "aptitude"}),
        201,
    )
    assert (
        post(
            author,
            "skill-assessments/" + draft["id"] + "/publish",
            {"expected_updated_at": draft["updated_at"]},
        ).status_code
        == 403
    )
    assert (
        api(setup["student"])
        .get("/api/v1/skill-assessments/" + draft["id"])
        .status_code
        == 404
    )
    assert (
        post(
            api(setup["reviewer"]),
            "skill-assessments/" + draft["id"] + "/publish",
            {"expected_updated_at": draft["updated_at"]},
        ).status_code
        == 400
    )
    assert (
        post(
            api(setup["student"]),
            "skill-assessments",
            {"title": "Forged", "dimension": "technical"},
        ).status_code
        == 403
    )
    assert (
        post(
            author,
            "skill-assessments/" + setup["assessment"]["id"] + "/attempts",
            {"request_id": str(uuid.uuid4())},
        ).status_code
        == 403
    )


def test_attempt_limit_and_archived_assessment_history(setup):
    student = api(setup["student"])
    for _ in range(3):
        submit(setup, start(setup))
    assert (
        post(
            student,
            "skill-assessments/" + setup["assessment"]["id"] + "/attempts",
            {"request_id": str(uuid.uuid4())},
        ).status_code
        == 409
    )
    assert (
        post(
            api(setup["author"]),
            "skill-assessments/" + setup["assessment"]["id"] + "/archive",
        ).status_code
        == 200
    )
    assert (
        student.get(
            "/api/v1/skill-assessments/" + setup["assessment"]["id"]
        ).status_code
        == 404
    )
    assert data(student.get("/api/v1/skill-attempts"))["count"] == 3


def test_skill_graph_shared_catalogue_cycles_and_permission(setup):
    admin, student = api(setup["admin"]), api(setup["student"])
    third = data(
        post(
            admin,
            "skills",
            {
                "name": "Frameworks",
                "dimension": "technical",
                "category": "Backend",
                "is_active": True,
            },
        ),
        201,
    )
    assert (
        data(admin.get("/api/v1/industry-skills/" + third["id"]))["id"] == third["id"]
    )
    source = "skills/" + third["id"] + "/relationships"
    edge = data(
        post(
            admin,
            source,
            {"kind": "prerequisite", "related_skill": str(setup["technical"].pk)},
        ),
        201,
    )
    assert (
        data(
            post(
                admin,
                source,
                {"kind": "prerequisite", "related_skill": str(setup["technical"].pk)},
            )
        )["id"]
        == edge["id"]
    )
    assert (
        post(
            admin,
            "skills/" + str(setup["technical"].pk) + "/relationships",
            {"kind": "prerequisite", "related_skill": third["id"]},
        ).status_code
        == 400
    )
    assert (
        post(
            admin, source, {"kind": "prerequisite", "related_skill": third["id"]}
        ).status_code
        == 400
    )
    assert (
        post(
            student,
            source,
            {"kind": "related", "related_skill": str(setup["communication"].pk)},
        ).status_code
        == 403
    )
    assert data(student.get("/api/v1/" + source))["count"] == 1
    assert data(student.get("/api/v1/skills?dimension=communication"))["count"] == 1


def test_graph_related_reverse_duplicates_and_inactive_skills(setup):
    admin = api(setup["admin"])
    assert (
        post(
            admin,
            "skills/" + str(setup["technical"].pk) + "/relationships",
            {"kind": "related", "related_skill": str(setup["communication"].pk)},
        ).status_code
        == 201
    )
    assert (
        post(
            admin,
            "skills/" + str(setup["communication"].pk) + "/relationships",
            {"kind": "related", "related_skill": str(setup["technical"].pk)},
        ).status_code
        == 400
    )
    assert (
        data(
            api(setup["student"]).get(
                "/api/v1/skills/" + str(setup["communication"].pk) + "/relationships"
            )
        )["count"]
        == 1
    )
    setup["communication"].is_active = False
    setup["communication"].save()
    assert (
        data(
            api(setup["student"]).get(
                "/api/v1/skills/" + str(setup["technical"].pk) + "/relationships"
            )
        )["count"]
        == 0
    )


def test_skill_mappings_role_table_is_single_source_and_inputs(setup, phase2):
    admin, student = api(setup["admin"]), api(setup["student"])
    row = {
        "skill": str(setup["technical"].pk),
        "target_type": "role",
        "target_id": str(setup["role"].pk),
        "required_level": "intermediate",
        "importance": 3,
    }
    mapping = data(post(admin, "skill-mappings", row))
    assert RoleSkillMapping.objects.filter(pk=mapping["id"]).exists()
    assert post(admin, "skill-mappings", {**row, "importance": 5}).status_code == 409
    subject = data(
        post(
            admin,
            "skill-mappings",
            {**row, "target_type": "subject", "target_id": str(phase2["subject"].pk)},
        ),
        201,
    )
    page = data(
        student.get("/api/v1/skill-mappings?skill=" + str(setup["technical"].pk))
    )
    assert {item["target_type"] for item in page["results"]} == {"subject", "role"}
    assert subject["target_type"] == "subject"
    assert student.get("/api/v1/skill-mappings?target_type=invalid").status_code == 400
    assert post(student, "skill-mappings", row).status_code == 403
    assert (
        post(
            admin,
            "skill-mappings",
            {**row, "target_type": "topic", "target_id": str(uuid.uuid4())},
        ).status_code
        == 404
    )


def test_policies_independent_approval_immutability_and_no_default(setup):
    admin = api(setup["admin"])
    draft = data(
        post(
            admin,
            "readiness-policies",
            {
                "name": "Draft",
                "version": 1,
                "dimension_weights": {"technical": 100},
                "level_thresholds": {
                    "beginner": 30,
                    "intermediate": 60,
                    "advanced": 90,
                },
            },
        ),
        201,
    )
    assert (
        post(
            admin,
            "readiness-policies/" + draft["id"] + "/approve",
            {"expected_updated_at": draft["updated_at"]},
        ).status_code
        == 403
    )
    assert (
        admin.patch(
            "/api/v1/readiness-policies/" + setup["policy"]["id"],
            {"dimension_weights": {"technical": 100}},
            format="json",
        ).status_code
        == 403
    )
    assert (
        post(
            admin,
            "readiness-policies",
            {
                "name": "Bad",
                "version": 1,
                "dimension_weights": {"technical": 99},
                "level_thresholds": {
                    "beginner": 30,
                    "intermediate": 60,
                    "advanced": 90,
                },
            },
        ).status_code
        == 400
    )
    assert (
        post(
            api(setup["student"]),
            "skill-gap-reports",
            report_input(setup, policy_id=draft["id"]),
        ).status_code
        == 404
    )
    assert (
        api(setup["student"])
        .get("/api/v1/readiness-policies/" + draft["id"])
        .status_code
        == 404
    )


def test_gap_report_missing_evidence_conservative_and_private(setup):
    student = api(setup["student"])
    body = report_input(setup)
    result = data(post(student, "skill-gap-reports", body), 201)
    assert result["report"]["status"] == "no_evidence"
    assert result["report"]["score_percent"] == 0
    assert result["report"]["evidence_coverage_percent"] == 0
    assert all(item["gap_status"] == "unknown" for item in result["report"]["skills"])
    assert data(post(student, "skill-gap-reports", body), 201)["id"] == result["id"]
    assert SkillGapReport.objects.count() == 1
    assert (
        api(setup["author"])
        .get("/api/v1/skill-gap-reports/" + result["id"])
        .status_code
        == 404
    )
    assert (
        data(
            student.get("/api/v1/career-roles/" + str(setup["role"].pk) + "/skill-gaps")
        )["count"]
        == 1
    )
    assert (
        data(
            api(setup["author"]).get(
                "/api/v1/career-roles/" + str(setup["role"].pk) + "/skill-gaps"
            )
        )["count"]
        == 0
    )


def test_readiness_score_uses_approved_weights_and_evidence(setup):
    submit(setup, start(setup))
    student = api(setup["student"])
    profile = data(
        post(student, "readiness-profiles", {"role": str(setup["role"].pk)}), 201
    )
    body = {
        "request_id": str(uuid.uuid4()),
        "profile_id": profile["id"],
        "policy_id": setup["policy"]["id"],
    }
    score = data(post(student, "readiness/scores", body), 201)
    assert score["report"]["score_percent"] == 70
    assert score["report"]["evidence_coverage_percent"] == 70
    assert score["report"]["status"] == "partial_evidence"
    assert score["report"]["policy"]["version"] == 1
    assert (
        data(student.get("/api/v1/readiness/" + score["id"] + "/evidence"))["count"]
        == 1
    )
    assert data(student.get("/api/v1/readiness/history"))["count"] == 1
    assert data(post(student, "readiness/scores", body), 201)["id"] == score["id"]
    assert ReadinessScore.objects.count() == 1
    assert (
        api(setup["author"])
        .get("/api/v1/readiness/" + score["id"] + "/evidence")
        .status_code
        == 404
    )
    assert (
        post(
            api(setup["author"]),
            "readiness/scores",
            {**body, "request_id": str(uuid.uuid4())},
        ).status_code
        == 404
    )


def test_latest_evidence_not_best_and_freshness_filter(setup):
    submit(setup, start(setup), True)
    latest = submit(setup, start(setup), False)
    student = api(setup["student"])
    gap = data(post(student, "skill-gap-reports", report_input(setup)), 201)
    technical = next(
        item
        for item in gap["report"]["skills"]
        if item["skill_id"] == str(setup["technical"].pk)
    )
    assert technical["measured_score_percent"] == 0
    assert technical["gap_status"] == "below_target"
    SkillEvidence.objects.filter(attempt_id=latest["id"]).update(
        earned_at=timezone.now() - timedelta(days=40)
    )
    older = data(post(student, "skill-gap-reports", report_input(setup)), 201)
    assert (
        next(
            item
            for item in older["report"]["skills"]
            if item["skill_id"] == str(setup["technical"].pk)
        )["measured_score_percent"]
        == 100
    )


def test_revocation_excludes_future_scores_preserves_history(setup):
    submit(setup, start(setup))
    student = api(setup["student"])
    old = data(post(student, "skill-gap-reports", report_input(setup)), 201)
    assert (
        post(
            api(setup["author"]),
            "skill-assessments/" + setup["assessment"]["id"] + "/revoke",
            {"reason": "Invalid question"},
        ).status_code
        == 403
    )
    assert (
        post(
            api(setup["admin"]),
            "skill-assessments/" + setup["assessment"]["id"] + "/revoke",
            {"reason": "Invalid question"},
        ).status_code
        == 200
    )
    current = data(post(student, "skill-gap-reports", report_input(setup)), 201)
    assert current["report"]["status"] == "no_evidence"
    historical = data(student.get("/api/v1/skill-gap-reports/" + old["id"]))
    assert historical["report"] == old["report"]
    assert len(historical["evidence_status"]["revoked_ids"]) == 1


def test_evidence_coverage_minimum_items_and_retired_policy(setup):
    submit(setup, start(setup))
    # Existing approved rubric is immutable; use a separately approved stricter version.
    policy = ReadinessPolicy.objects.get(pk=setup["policy"]["id"])
    policy.pk = None
    policy.version = 2
    policy.minimum_items_per_skill = 3
    policy.save()
    gap = data(
        post(
            api(setup["student"]),
            "skill-gap-reports",
            report_input(setup, policy_id=str(policy.pk)),
        ),
        201,
    )
    assert gap["report"]["status"] == "no_evidence"
    assert (
        post(
            api(setup["admin"]), "readiness-policies/" + str(policy.pk) + "/retire"
        ).status_code
        == 200
    )
    assert (
        post(
            api(setup["student"]),
            "skill-gap-reports",
            report_input(setup, policy_id=str(policy.pk)),
        ).status_code
        == 404
    )


def test_career_simulation_alternatives_and_roadmap(setup, phase2):
    submit(setup, start(setup))
    role = CareerRole.objects.create(
        name="Python developer",
        category=setup["role"].category,
        industry=setup["role"].industry,
        is_active=True,
    )
    RoleSkillMapping.objects.create(
        role=role, skill=setup["technical"], required_level="beginner"
    )
    # Communication is an explicit prerequisite and has a mapped learning topic.
    SkillRelationship.objects.create(
        skill=setup["technical"],
        related_skill=setup["communication"],
        kind="prerequisite",
    )
    assert (
        post(
            api(setup["admin"]),
            "skill-mappings",
            {
                "skill": str(setup["communication"].pk),
                "target_type": "topic",
                "target_id": str(phase2["topic"].pk),
            },
        ).status_code
        == 201
    )
    simulation = data(
        post(api(setup["student"]), "career-simulations", report_input(setup)), 201
    )
    assert simulation["report"]["simulation_method"] == "evidence_based_rules_v1"
    assert simulation["report"]["roadmap"][0]["skill_id"] == str(
        setup["communication"].pk
    )
    assert simulation["report"]["roadmap"][0]["resources"][0]["type"] == "topic"
    alternatives = data(
        api(setup["student"]).get(
            "/api/v1/career-simulations/" + simulation["id"] + "/alternatives"
        )
    )
    assert alternatives["alternatives"][0]["role"]["id"] == str(role.pk)
    assert alternatives["alternatives"][0]["score_percent"] == 100
    assert (
        api(setup["author"])
        .get("/api/v1/career-simulations/" + simulation["id"])
        .status_code
        == 404
    )


def test_report_request_conflict_and_missing_policy_dimension(setup):
    student = api(setup["student"])
    body = report_input(setup)
    report = data(post(student, "skill-gap-reports", body), 201)
    assert report["id"]
    assert (
        post(
            student, "skill-gap-reports", {**body, "role_id": str(uuid.uuid4())}
        ).status_code
        == 409
    )
    ReadinessPolicy.objects.filter(pk=setup["policy"]["id"]).update(
        dimension_weights={"technical": 100}
    )
    assert post(student, "skill-gap-reports", report_input(setup)).status_code == 400


def test_report_staleness_and_retired_requirement_cannot_inflate_score(setup):
    submit(setup, start(setup))
    student = api(setup["student"])
    report = data(post(student, "skill-gap-reports", report_input(setup)), 201)
    assert report["evidence_status"]["requirements_changed"] is False
    RoleSkillMapping.objects.filter(
        role=setup["role"], skill=setup["technical"]
    ).update(required_level="advanced")
    historical = data(student.get("/api/v1/skill-gap-reports/" + report["id"]))
    assert historical["evidence_status"]["requirements_changed"] is True
    assert historical["report"] == report["report"]
    setup["communication"].is_active = False
    setup["communication"].save()
    assert post(student, "skill-gap-reports", report_input(setup)).status_code == 400


def test_reviewed_skill_dimension_cannot_change(setup):
    assert (
        api(setup["admin"])
        .patch(
            "/api/v1/industry-skills/" + str(setup["technical"].pk),
            {"dimension": "communication"},
            format="json",
        )
        .status_code
        == 400
    )
    assert (
        api(setup["admin"])
        .patch(
            "/api/v1/skills/" + str(setup["technical"].pk),
            {"dimension": "domain"},
            format="json",
        )
        .status_code
        == 400
    )


@pytest.mark.parametrize(
    "dimension",
    ["technical", "aptitude", "communication", "reasoning", "domain", "subject"],
)
def test_all_six_skill_assessment_dimensions(setup, dimension):
    author, reviewer, student = (
        api(setup["author"]),
        api(setup["reviewer"]),
        api(setup["student"]),
    )
    skill = IndustrySkill.objects.create(
        name=dimension + " assessment skill", dimension=dimension, is_active=True
    )
    assessment = data(
        post(
            author,
            "skill-assessments",
            {"title": dimension + " assessment", "dimension": dimension},
        ),
        201,
    )
    question = data(
        post(
            author,
            "admin/skill-questions",
            {
                "assessment": assessment["id"],
                "skill": str(skill.pk),
                "prompt": "Choose the correct statement",
                "options": ["Valid", "Invalid"],
                "answer_index": 0,
                "explanation": "The first statement satisfies this exercise.",
            },
        ),
        201,
    )
    fresh = data(author.get("/api/v1/skill-assessments/" + assessment["id"]))
    assert (
        post(
            reviewer,
            "skill-assessments/" + assessment["id"] + "/publish",
            {"expected_updated_at": assessment["updated_at"]},
        ).status_code
        == 409
    )
    assert (
        post(
            reviewer,
            "skill-assessments/" + assessment["id"] + "/publish",
            {"expected_updated_at": fresh["updated_at"]},
        ).status_code
        == 200
    )
    attempt = data(
        post(
            student,
            "skill-assessments/" + assessment["id"] + "/attempts",
            {"request_id": str(uuid.uuid4())},
        ),
        201,
    )
    result = data(
        post(
            student,
            "skill-attempts/" + attempt["id"] + "/submit",
            {
                "revision": 1,
                "answers": [{"question_id": question["id"], "answer": 0}],
                "score_percent": 1,
                "owner": str(setup["author"].pk),
            },
        )
    )
    assert result["result"]["skills"][0]["dimension"] == dimension
    assert result["result"]["score_percent"] == 100


def test_ordinary_academic_results_do_not_create_skill_evidence(setup):
    from assessments.models import Assessment, Attempt

    exam = Assessment.objects.create(
        owner=setup["author"],
        title="Academic mock",
        kind="mock",
        duration_seconds=600,
        questions=[],
    )
    Attempt.objects.create(
        owner=setup["student"],
        assessment=exam,
        request_id=uuid.uuid4(),
        deadline=timezone.now(),
        submitted_at=timezone.now(),
        state="submitted",
        questions=[],
        result={"score_percent": 100},
    )
    report = data(
        post(api(setup["student"]), "skill-gap-reports", report_input(setup)), 201
    )
    assert report["report"]["status"] == "no_evidence"
    assert not SkillEvidence.objects.exists()


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("same_key", [True, False])
def test_concurrent_skill_attempt_start_does_not_duplicate(setup, same_key):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from django.db import close_old_connections

    barrier = Barrier(2)
    key = str(uuid.uuid4())

    def execute(index):
        close_old_connections()
        try:
            barrier.wait(timeout=10)
            response = post(
                api(setup["student"]),
                "skill-assessments/" + setup["assessment"]["id"] + "/attempts",
                {"request_id": key if same_key or index == 0 else str(uuid.uuid4())},
            )
            return response.status_code
        finally:
            close_old_connections()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = sorted(pool.map(execute, [0, 1]))
    assert results == ([201, 201] if same_key else [201, 409])
    assert SkillAttempt.objects.filter(owner=setup["student"]).count() == 1


@pytest.mark.django_db(transaction=True)
def test_concurrent_graph_edits_cannot_create_cycle(setup):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from django.db import close_old_connections

    barrier = Barrier(2)
    skill_ids = [str(setup["technical"].pk), str(setup["communication"].pk)]

    def execute(index):
        close_old_connections()
        try:
            barrier.wait(timeout=10)
            return post(
                api(setup["admin"] if index == 0 else setup["second_admin"]),
                "skills/" + skill_ids[index] + "/relationships",
                {"kind": "prerequisite", "related_skill": skill_ids[1 - index]},
            ).status_code
        finally:
            close_old_connections()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = sorted(pool.map(execute, [0, 1]))
    assert results == [201, 400]
    assert SkillRelationship.objects.filter(kind="prerequisite").count() == 1


def test_skill_attempt_subscription_gate_and_exactly_once_usage(setup, settings):
    from subscriptions.models import CreditTransaction

    settings.SUBSCRIPTIONS_ENFORCED = True
    student = api(setup["student"])
    body = {"request_id": str(uuid.uuid4())}
    assert (
        post(
            student,
            "skill-assessments/" + setup["assessment"]["id"] + "/attempts",
            body,
        ).status_code
        == 403
    )
    assert not SkillAttempt.objects.exists()
    assert not CreditTransaction.objects.filter(feature="skill_assessment").exists()
    settings.SUBSCRIPTIONS_ENFORCED = False
    key = body["request_id"]
    first = start(setup, key)
    assert start(setup, key)["id"] == first["id"]
    assert (
        CreditTransaction.objects.filter(
            feature="skill_assessment", kind="consume"
        ).count()
        == 1
    )
    assert (
        post(
            student,
            "skill-assessments/" + setup["assessment"]["id"] + "/attempts",
            {**body, "domain_id": str(uuid.uuid4())},
        ).status_code
        == 409
    )
