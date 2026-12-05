import io
import uuid
import zipfile
from datetime import timedelta

import pytest
from django.utils import timezone

from challenges.models import Challenge, ChallengeParticipant
from documents.models import Document
from tests.test_universities_portfolio import (  # noqa: F401
    api,
    data,
    earn,
    invite,
    post,
    user,
)
from tests.test_universities_portfolio import (
    campus as _campus,
)
from universities.models import InstitutionMembership

campus = _campus

pytestmark = pytest.mark.django_db


def curriculum(campus):
    return data(
        post(
            api(campus["author"]),
            "curricula",
            {
                "program_id": campus["program"]["id"],
                "term_id": campus["term"]["id"],
                "title": "Computing curriculum",
                "version": 1,
            },
        ),
        201,
    )


def mapping(campus, row, **overrides):
    body = {
        "revision": row["revision"],
        "mappings": [
            {
                "skill_id": str(campus["skill"].pk),
                "subject_id": str(campus["subject"].pk),
                "level": "beginner",
                "rationale": "Reviewed syllabus objectives.",
            }
        ],
    }
    body.update(overrides)
    return post(
        api(campus["author"]), "curricula/" + row["id"] + "/skill-mappings", body
    )


def curriculum_review(campus, row, decision, actor=None, key=None):
    return post(
        api(actor or campus["author"]),
        "curricula/" + row["id"] + "/reviews",
        {
            "request_id": key or str(uuid.uuid4()),
            "revision": row["revision"],
            "decision": decision,
            "reason": "Checked syllabus coverage and provenance.",
        },
    )


def test_curriculum_independent_review_and_immutable_approved_version(campus):
    row = curriculum(campus)
    row = data(mapping(campus, row))
    row = data(curriculum_review(campus, row, "submit"))
    assert curriculum_review(campus, row, "approve").status_code == 403
    key = str(uuid.uuid4())
    row = data(curriculum_review(campus, row, "approve", campus["reviewer"], key))
    assert row["status"] == "approved"
    assert (
        data(curriculum_review(campus, row, "approve", campus["reviewer"], key))[
            "status"
        ]
        == "approved"
    )
    assert mapping(campus, row).status_code == 409
    assert len(row["reviews"]) == 2


def test_curriculum_mapping_scope_duplicates_and_atomic_revision(campus):
    from knowledge.models import Subject

    row = curriculum(campus)
    foreign = Subject.objects.create(name="Not in this program", slug="not-in-program")
    body = {
        "revision": row["revision"],
        "mappings": [
            {
                "skill_id": str(campus["skill"].pk),
                "subject_id": str(foreign.pk),
                "level": "beginner",
                "rationale": "Forged mapping",
            }
        ],
    }
    assert mapping(campus, row, **body).status_code == 400
    row = data(mapping(campus, row))
    assert mapping(campus, {**row, "revision": 1}).status_code == 409
    item = {
        "skill_id": str(campus["skill"].pk),
        "subject_id": str(campus["subject"].pk),
        "level": "beginner",
        "rationale": "Mapped",
    }
    assert mapping(campus, row, mappings=[item, item]).status_code == 400
    current = data(api(campus["author"]).get("/api/v1/curricula/" + row["id"]))
    assert len(current["mappings"]) == 1 and current["revision"] == row["revision"]
    assert (
        api(campus["student"]).get("/api/v1/curricula/" + row["id"]).status_code == 404
    )
    assert api(campus["admin"]).get("/api/v1/curricula/" + row["id"]).status_code == 404


def test_curriculum_gaps_retired_resources_and_provisional_coverage(campus):
    row = data(mapping(campus, curriculum(campus)))
    endpoint = (
        "/api/v1/curricula/"
        + row["id"]
        + "/industry-gaps?role_id="
        + str(campus["role"].pk)
    )
    result = data(api(campus["reviewer"]).get(endpoint))
    assert result["skills"][0]["status"] == "below_target" and not result["approved"]
    campus["subject"].is_active = False
    campus["subject"].save()
    assert (
        data(api(campus["reviewer"]).get(endpoint))["skills"][0]["status"] == "missing"
    )
    assert curriculum_review(campus, row, "submit").status_code == 400


def intervention(campus):
    return data(
        post(
            api(campus["reviewer"]),
            "interventions",
            {
                "request_id": str(uuid.uuid4()),
                "cohort_id": campus["cohort"]["id"],
                "student_id": str(campus["student"].pk),
                "title": "Practice support",
                "concern": "Repeated gaps in reviewed practice.",
                "action_plan": "Weekly mentoring and a remedial class.",
                "follow_up_on": timezone.localdate().isoformat(),
            },
        ),
        201,
    )


def test_intervention_mentor_followups_revision_and_terminal_state(campus):
    row = intervention(campus)
    faculty = api(campus["reviewer"])
    root = "interventions/" + row["id"]
    body = {
        "request_id": str(uuid.uuid4()),
        "revision": row["revision"],
        "mentor_membership_id": campus["faculty_membership"]["id"],
    }
    row = data(post(faculty, root + "/assign-mentor", body))
    assert (
        data(post(faculty, root + "/assign-mentor", body))["revision"]
        == row["revision"]
    )
    row = data(
        post(
            faculty,
            root + "/follow-ups",
            {
                "request_id": str(uuid.uuid4()),
                "revision": row["revision"],
                "notes": "Completed first remedial class.",
                "activity": "remedial_class",
                "occurred_at": timezone.now().isoformat(),
            },
        )
    )
    assert row["status"] == "in_progress" and len(row["events"]) == 2
    update = {
        "request_id": str(uuid.uuid4()),
        "revision": row["revision"],
        "status": "resolved",
    }
    assert faculty.patch("/api/v1/" + root, update, format="json").status_code == 400
    update["outcome"] = "Follow-up assessment reviewed; support objective met."
    row = data(faculty.patch("/api/v1/" + root, update, format="json"))
    assert row["status"] == "resolved"
    assert (
        data(faculty.patch("/api/v1/" + root, update, format="json"))["revision"]
        == row["revision"]
    )
    assert (
        post(
            faculty,
            root + "/assign-mentor",
            {**body, "request_id": str(uuid.uuid4()), "revision": row["revision"]},
        ).status_code
        == 409
    )


def test_intervention_consent_withdrawal_and_read_only_student(campus):
    row = intervention(campus)
    endpoint = "/api/v1/interventions/" + row["id"]
    assert api(campus["student"]).get(endpoint).status_code == 200
    assert api(campus["student"]).patch(endpoint, {}, format="json").status_code == 403
    assert api(campus["admin"]).get(endpoint).status_code == 404
    InstitutionMembership.objects.filter(pk=campus["student_membership"]["id"]).update(
        share_learning_data=False
    )
    assert api(campus["reviewer"]).get(endpoint).status_code == 404
    assert api(campus["student"]).get(endpoint).status_code == 200


def test_intervention_rejects_mentor_outside_assigned_cohort(campus):
    row = intervention(campus)
    owner_member = InstitutionMembership.objects.get(
        institution_id=campus["institution"]["id"], role="institution_admin"
    )
    assert (
        post(
            api(campus["reviewer"]),
            "interventions/" + row["id"] + "/assign-mentor",
            {
                "request_id": str(uuid.uuid4()),
                "revision": 1,
                "mentor_membership_id": str(owner_member.pk),
            },
        ).status_code
        == 404
    )


def test_institution_reports_private_exports_and_stale_consent(campus):
    owner = api(campus["author"])
    row = data(
        owner.get(
            "/api/v1/institution-reports?institution_id=" + campus["institution"]["id"]
        )
    )
    assert row["snapshot"]["cohorts"][0]["suppressed"]
    endpoint = "/api/v1/reports/" + row["id"] + "/export?format="
    assert api(campus["admin"]).get(endpoint + "pdf").status_code == 404
    assert api(campus["reviewer"]).get(endpoint + "xlsx").status_code == 404
    pdf = owner.get(endpoint + "pdf")
    assert pdf.status_code == 200 and b"".join(pdf.streaming_content).startswith(
        b"%PDF"
    )
    spreadsheet = owner.get(endpoint + "xlsx")
    assert spreadsheet.status_code == 200
    with zipfile.ZipFile(
        io.BytesIO(b"".join(spreadsheet.streaming_content))
    ) as archive:
        assert "xl/worksheets/sheet2.xml" in archive.namelist()
    InstitutionMembership.objects.filter(pk=campus["student_membership"]["id"]).update(
        share_readiness_data=False
    )
    assert owner.get(endpoint + "xlsx").status_code == 409
    assert owner.get(endpoint + "csv").status_code == 400


def test_department_reports_benchmarks_and_no_cross_institution_leak(campus):
    owner = api(campus["author"])
    endpoint = (
        "/api/v1/department-reports?institution_id=" + campus["institution"]["id"]
    )
    assert owner.get(endpoint).status_code == 400
    row = data(owner.get(endpoint + "&department_id=" + campus["department"]["id"]))
    assert row["department"] == campus["department"]["id"]
    assert (
        api(campus["student"])
        .get(endpoint + "&department_id=" + campus["department"]["id"])
        .status_code
        == 404
    )
    benchmark = data(
        owner.get("/api/v1/benchmarks?institution_id=" + campus["institution"]["id"])
    )
    assert (
        len(benchmark["groups"]) == 1
        and benchmark["groups"][0]["cohorts"][0]["mean_readiness_percent"] is None
    )
    assert (
        owner.get("/api/v1/benchmarks?institution_id=" + str(uuid.uuid4())).status_code
        == 404
    )


def test_spreadsheet_strings_are_not_executable_formulas(campus):
    from universities.models import Cohort

    Cohort.objects.filter(pk=campus["cohort"]["id"]).update(
        name='=HYPERLINK("https://example.com","click")'
    )
    owner = api(campus["author"])
    row = data(owner.get("/api/v1/institution-reports"))
    result = owner.get("/api/v1/reports/" + row["id"] + "/export?format=xlsx")
    assert result.status_code == 200
    with zipfile.ZipFile(io.BytesIO(b"".join(result.streaming_content))) as archive:
        assert b"<f>" not in archive.read("xl/worksheets/sheet2.xml")


@pytest.fixture
def challenge(campus):
    admin = api(campus["admin"])
    now = timezone.now()
    row = data(
        post(
            admin,
            "challenges",
            {
                "title": "Build an accessible learning tool",
                "description": "A practical industry challenge.",
                "instructions": "Submit code and a short explanation.",
                "industry": str(campus["role"].industry_id),
                "skills": [str(campus["skill"].pk)],
                "reviewers": [str(campus["reviewer"].pk)],
                "registration_closes_at": (now + timedelta(days=2)).isoformat(),
                "submissions_open_at": (now - timedelta(hours=1)).isoformat(),
                "submissions_close_at": (now + timedelta(days=3)).isoformat(),
                "max_team_size": 3,
                "certificate_pass_percent": 60,
                "rubric": [
                    {"key": "correctness", "label": "Correctness", "weight": 70},
                    {"key": "clarity", "label": "Clarity", "weight": 30},
                ],
            },
        ),
        201,
    )
    # Institution approval fixture creates a second independent administrator.
    from accounts.models import User

    approver = User.objects.get(email="second-admin@campus.example")
    row = data(
        post(
            api(approver),
            "challenges/" + row["id"] + "/status",
            {"revision": row["revision"], "status": "published"},
        )
    )
    return row


def registration(campus, challenge, members=None):
    return data(
        post(
            api(campus["student"]),
            "challenges/" + challenge["id"] + "/registrations",
            {
                "request_id": str(uuid.uuid4()),
                "team_name": "Learning builders",
                "member_ids": [str(member.pk) for member in members or []],
            },
        ),
        201,
    )


def submit(campus, challenge, registration, **overrides):
    body = {
        "request_id": str(uuid.uuid4()),
        "registration_id": registration["id"],
        "text": "Private solution and explanation.",
    }
    body.update(overrides)
    return post(
        api(campus["student"]), "challenges/" + challenge["id"] + "/submissions", body
    )


def review_submission(campus, submission, **overrides):
    body = {
        "request_id": str(uuid.uuid4()),
        "rubric_scores": {"correctness": 80, "clarity": 90},
        "feedback": "Solution reviewed against the published rubric.",
    }
    body.update(overrides)
    return post(
        api(campus["reviewer"]),
        "challenge-submissions/" + submission["id"] + "/reviews",
        body,
    )


def test_challenge_draft_publication_and_privileged_creation(campus, challenge):
    assert (
        api(campus["student"]).get("/api/v1/challenges/" + challenge["id"]).status_code
        == 200
    )
    assert post(api(campus["student"]), "challenges", {}).status_code == 403
    draft = Challenge.objects.create(
        author=campus["admin"],
        title="Private draft",
        industry=campus["role"].industry,
        rubric=[],
        registration_closes_at=timezone.now() + timedelta(days=1),
        submissions_open_at=timezone.now(),
        submissions_close_at=timezone.now() + timedelta(days=2),
    )
    assert (
        api(campus["student"]).get("/api/v1/challenges/" + str(draft.pk)).status_code
        == 404
    )
    assert (
        post(
            api(campus["admin"]),
            "challenges/" + str(draft.pk) + "/status",
            {"revision": 1, "status": "published"},
        ).status_code
        == 403
    )


def test_team_invitation_acceptance_and_unique_participation(campus, challenge):
    teammate = user("team-mate@example.com")
    team = registration(campus, challenge, [teammate])
    assert submit(campus, challenge, team).status_code == 409
    root = "challenges/" + challenge["id"] + "/registrations"
    assert (
        post(
            api(campus["author"]),
            root,
            {"action": "accept", "registration_id": team["id"]},
        ).status_code
        == 404
    )
    accepted = data(
        post(api(teammate), root, {"action": "accept", "registration_id": team["id"]})
    )
    assert accepted["participants"][0]["status"] == "accepted"
    assert (
        post(api(teammate), root, {"request_id": str(uuid.uuid4())}).status_code == 409
    )
    submission = data(submit(campus, challenge, team), 201)
    assert (
        api(teammate)
        .get("/api/v1/challenge-submissions/" + submission["id"])
        .status_code
        == 200
    )
    assert (
        api(campus["author"])
        .get("/api/v1/challenge-submissions/" + submission["id"])
        .status_code
        == 404
    )
    assert (
        post(
            api(teammate), root, {"action": "decline", "registration_id": team["id"]}
        ).status_code
        == 409
    )


def test_challenge_review_weighted_score_and_certificates(campus, challenge):
    team = registration(campus, challenge)
    submission = data(submit(campus, challenge, team), 201)
    assert (
        review_submission(
            campus, submission, rubric_scores={"correctness": 100}
        ).status_code
        == 400
    )
    key = str(uuid.uuid4())
    result = data(review_submission(campus, submission, request_id=key))
    assert result["evaluation"]["score_percent"] == "83.00"
    assert (
        data(review_submission(campus, submission, request_id=key))["evaluation"]["id"]
        == result["evaluation"]["id"]
    )
    assert review_submission(campus, submission).status_code == 409
    certificate = data(
        api(campus["student"]).get(
            "/api/v1/challenge-submissions/" + submission["id"] + "/certificate"
        )
    )
    assert certificate["score_percent"] == "83.00"
    result = api(campus["student"]).get(
        "/api/v1/challenge-submissions/"
        + submission["id"]
        + "/certificate?download=pdf"
    )
    assert b"".join(result.streaming_content).startswith(b"%PDF")


def test_challenge_deadlines_idempotency_and_final_submission(campus, challenge):
    team = registration(campus, challenge)
    key = str(uuid.uuid4())
    first = data(submit(campus, challenge, team, request_id=key), 201)
    assert data(submit(campus, challenge, team, request_id=key))["id"] == first["id"]
    assert submit(campus, challenge, team).status_code == 409
    Challenge.objects.filter(pk=challenge["id"]).update(
        submissions_close_at=timezone.now() - timedelta(seconds=1),
        registration_closes_at=timezone.now() - timedelta(seconds=2),
    )
    assert data(submit(campus, challenge, team, request_id=key))["id"] == first["id"]
    assert (
        post(
            api(campus["author"]),
            "challenges/" + challenge["id"] + "/registrations",
            {"request_id": str(uuid.uuid4())},
        ).status_code
        == 409
    )


def test_challenge_artifact_generation_and_cancellation_revoke_certificate(
    campus, challenge
):
    team = registration(campus, challenge)
    doc = Document.objects.create(
        owner=campus["student"],
        name="artifact.txt",
        storage_key="private/artifact.txt",
        file_type="txt",
        size=10,
        sha256="d" * 64,
        state="completed",
        scan_status="clean",
    )
    submission = data(submit(campus, challenge, team, document_ids=[str(doc.pk)]), 201)
    data(review_submission(campus, submission))
    endpoint = "/api/v1/challenge-submissions/" + submission["id"] + "/certificate"
    assert api(campus["student"]).get(endpoint).status_code == 200
    doc.generation = uuid.uuid4()
    doc.save()
    assert api(campus["student"]).get(endpoint).status_code == 409
    Challenge.objects.filter(pk=challenge["id"]).update(status="cancelled")
    assert api(campus["student"]).get(endpoint).status_code == 409


def test_placement_reports_private_curated_requirements(campus):
    student = api(campus["student"])
    earn(campus)
    gap = data(
        post(
            student,
            "skill-gap-reports",
            {
                "request_id": str(uuid.uuid4()),
                "role_id": str(campus["role"].pk),
                "policy_id": str(campus["policy"].pk),
            },
        ),
        201,
    )
    result = data(student.get("/api/v1/placement/reports"))
    assert result["skill_gap_reports"][0]["id"] == gap["id"]
    assert (
        data(api(campus["reviewer"]).get("/api/v1/placement/reports"))[
            "skill_gap_reports"
        ]
        == []
    )
    result = data(
        student.get(
            "/api/v1/placement/roles/" + str(campus["role"].pk) + "/requirements"
        )
    )
    assert result["skills"][0]["required_level"] == "intermediate"
    assert "preparation_resources" in result
    campus["role"].is_active = False
    campus["role"].save()
    assert (
        student.get(
            "/api/v1/placement/roles/" + str(campus["role"].pk) + "/requirements"
        ).status_code
        == 404
    )
    assert data(student.get("/api/v1/placement/reports"))["skill_gap_reports"] == []


def test_placement_insights_exclude_expired_trends(campus):
    from careers.models import IndustryTrend

    today = timezone.localdate()
    IndustryTrend.objects.create(
        industry=campus["role"].industry,
        title="Outdated observation",
        summary="Old information",
        source_url="https://example.com/evidence",
        source_name="Source",
        observed_on=today - timedelta(days=10),
        expires_on=today - timedelta(days=1),
        region="IN",
        direction="stable",
        is_active=True,
    )
    result = data(api(campus["student"]).get("/api/v1/placement/insights"))
    assert result["trends"] == []


def test_intervention_candidates_require_both_consents_and_human_threshold(campus):
    endpoint = "/api/v1/interventions/candidates?cohort_id=" + campus["cohort"]["id"]
    faculty = api(campus["reviewer"])
    result = data(faculty.get(endpoint))
    assert result["candidates"][0]["status"] == "no_evidence"
    InstitutionMembership.objects.filter(pk=campus["student_membership"]["id"]).update(
        share_readiness_data=False
    )
    assert data(faculty.get(endpoint))["candidates"] == []
    assert api(campus["admin"]).get(endpoint).status_code == 404


def test_report_exports_expire_and_admin_membership_revocation_applies(campus):
    from universities.models import InstitutionReport

    owner = api(campus["author"])
    first = data(owner.get("/api/v1/institution-reports"))
    assert data(owner.get("/api/v1/institution-reports"))["id"] == first["id"]
    endpoint = "/api/v1/reports/" + first["id"] + "/export?format=pdf"
    InstitutionReport.objects.filter(pk=first["id"]).update(
        created_at=timezone.now() - timedelta(hours=25)
    )
    assert owner.get(endpoint).status_code == 409
    InstitutionMembership.objects.filter(
        institution_id=campus["institution"]["id"], user=campus["author"]
    ).update(status="revoked")
    assert owner.get(endpoint).status_code == 404


def test_challenge_low_score_no_certificate_and_reviewer_cannot_compete(
    campus, challenge
):
    root = "challenges/" + challenge["id"]
    assert (
        post(
            api(campus["reviewer"]),
            root + "/registrations",
            {"request_id": str(uuid.uuid4())},
        ).status_code
        == 403
    )
    team = registration(campus, challenge)
    submission = data(submit(campus, challenge, team), 201)
    assert (
        post(
            api(campus["student"]),
            "challenge-submissions/" + submission["id"] + "/reviews",
            {
                "request_id": str(uuid.uuid4()),
                "rubric_scores": {"correctness": 100, "clarity": 100},
                "feedback": "Self review",
            },
        ).status_code
        == 403
    )
    data(
        review_submission(
            campus, submission, rubric_scores={"correctness": 20, "clarity": 30}
        )
    )
    assert (
        api(campus["student"])
        .get("/api/v1/challenge-submissions/" + submission["id"] + "/certificate")
        .status_code
        == 404
    )


def test_challenge_withdrawal_releases_invites_without_granting_access(
    campus, challenge
):
    teammate = user("withdrawn-invite@example.com")
    team = registration(campus, challenge, [teammate])
    root = "challenges/" + challenge["id"] + "/registrations"
    assert (
        data(
            post(
                api(campus["student"]),
                root,
                {"action": "withdraw", "registration_id": team["id"]},
            )
        )["status"]
        == "withdrawn"
    )
    assert (
        post(
            api(teammate), root, {"action": "accept", "registration_id": team["id"]}
        ).status_code
        == 409
    )
    assert (
        post(api(teammate), root, {"request_id": str(uuid.uuid4())}).status_code == 201
    )


def test_challenge_attachment_ownership_and_reviewer_revocation(campus, challenge):
    team = registration(campus, challenge)
    doc = Document.objects.create(
        owner=campus["author"],
        name="foreign.txt",
        storage_key="private/foreign.txt",
        file_type="txt",
        size=10,
        sha256="e" * 64,
        state="completed",
        scan_status="clean",
    )
    assert (
        submit(campus, challenge, team, document_ids=[str(doc.pk)]).status_code == 400
    )
    submission = data(submit(campus, challenge, team), 201)
    endpoint = "/api/v1/challenge-submissions/" + submission["id"]
    assert api(campus["reviewer"]).get(endpoint).status_code == 200
    campus["reviewer"].groups.clear()
    assert api(campus["reviewer"]).get(endpoint).status_code == 404
    assert (
        api(campus["student"])
        .get(endpoint + "/documents/" + str(doc.pk) + "/download")
        .status_code
        == 404
    )


@pytest.mark.django_db(transaction=True)
def test_concurrent_team_invitations_do_not_double_assign(campus, challenge):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from django.db import close_old_connections

    teammate = user("shared-teammate@example.com")
    captains = [campus["student"], user("other-captain@example.com")]
    barrier = Barrier(2)

    def register(captain):
        close_old_connections()
        try:
            barrier.wait(timeout=10)
            return post(
                api(captain),
                "challenges/" + challenge["id"] + "/registrations",
                {
                    "request_id": str(uuid.uuid4()),
                    "team_name": "Contending team",
                    "member_ids": [str(teammate.pk)],
                },
            ).status_code
        finally:
            close_old_connections()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(register, captains))
    assert sorted(results) == [201, 409]
    assert (
        ChallengeParticipant.objects.filter(user=teammate, status="invited").count()
        == 1
    )
