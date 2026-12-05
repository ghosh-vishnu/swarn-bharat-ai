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
from portfolio.models import PassportShareLink
from skills.models import (
    ReadinessPolicy,
    SkillAssessment,
    SkillAttempt,
    SkillEvidence,
)
from universities.models import CohortMembership, InstitutionMembership

pytestmark = pytest.mark.django_db


def api(user=None):
    client = APIClient()
    if user:
        client.force_authenticate(user)
    return client


def post(client, path, body=None):
    return client.post("/api/v1/" + path, body or {}, format="json")


def data(response, status=200):
    assert response.status_code == status, response.content
    return response.json()["data"]


def user(email):
    return User.objects.create_user(
        email, "Tenant-password1!", full_name=email.split("@")[0]
    )


@pytest.fixture
def campus(phase2):
    s = phase2
    owner, admin = api(s["author"]), api(s["admin"])
    institution = data(
        post(
            owner,
            "institutions",
            {"name": "Test University", "code": "test-university"},
        ),
        201,
    )
    assert institution["status"] == "pending"
    institution = data(
        post(admin, "institutions/" + institution["id"] + "/status", {"active": True})
    )
    root = "institutions/" + institution["id"] + "/"
    department = data(
        post(owner, root + "departments", {"name": "Computer Science", "code": "cs"}),
        201,
    )
    program = data(
        post(
            owner,
            root + "programs",
            {
                "name": "Computing",
                "code": "computing",
                "department": department["id"],
                "subjects": [str(s["subject"].pk)],
            },
        ),
        201,
    )
    today = timezone.localdate()
    term = data(
        post(
            owner,
            root + "terms",
            {
                "name": "Semester One",
                "academic_year": "2026-27",
                "starts_on": today.isoformat(),
                "ends_on": (today + timedelta(days=120)).isoformat(),
            },
        ),
        201,
    )
    skill = IndustrySkill.objects.create(
        name="Python portfolio skill", is_active=True, dimension="technical"
    )
    industry = Industry.objects.create(name="Software services", is_active=True)
    category = CareerCategory.objects.create(name="Computing careers", is_active=True)
    role = CareerRole.objects.create(
        name="Software developer", industry=industry, category=category, is_active=True
    )
    RoleSkillMapping.objects.create(
        role=role, skill=skill, required_level="intermediate"
    )
    second = user("second-admin@campus.example")
    second.groups.add(Group.objects.get(name="admin"))
    policy = ReadinessPolicy.objects.create(
        name="Campus approved rubric",
        version=1,
        author=s["admin"],
        approver=second,
        status="approved",
        approved_at=timezone.now(),
        dimension_weights={"technical": 100},
        level_thresholds={"beginner": 30, "intermediate": 60, "advanced": 85},
        minimum_items_per_skill=1,
        evidence_max_age_days=90,
    )
    cohort = data(
        post(
            owner,
            root + "cohorts",
            {
                "name": "Computing batch",
                "code": "cs-2026",
                "program": program["id"],
                "term": term["id"],
                "target_role": str(role.pk),
                "readiness_policy": str(policy.pk),
            },
        ),
        201,
    )
    result = {
        **s,
        "institution": institution,
        "root": root,
        "department": department,
        "program": program,
        "term": term,
        "cohort": cohort,
        "skill": skill,
        "role": role,
        "policy": policy,
    }
    result["faculty_membership"] = invite(
        result, s["reviewer"], "faculty", learning=False, readiness=False
    )
    result["student_membership"] = invite(
        result, s["student"], "student", learning=True, readiness=True
    )
    return result


def invite(campus, target, role="student", learning=True, readiness=True):
    owner = api(campus["author"])
    invitation = data(
        post(
            owner,
            "institution-memberships",
            {
                "institution_id": campus["institution"]["id"],
                "user_id": str(target.pk),
                "role": role,
            },
        ),
        201,
    )
    membership = data(
        post(
            api(target),
            "institution-memberships/" + invitation["id"] + "/accept",
            {"share_learning_data": learning, "share_readiness_data": readiness},
        )
    )
    assert (
        post(
            owner,
            "cohort-memberships",
            {"cohort_id": campus["cohort"]["id"], "membership_id": membership["id"]},
        ).status_code
        == 201
    )
    return membership


def earn(campus, owner=None, skill=None, score=75):
    owner = owner or campus["student"]
    skill = skill or campus["skill"]
    assessment = SkillAssessment.objects.create(
        author=campus["author"],
        reviewer=campus["reviewer"],
        title="Reviewed skill assessment",
        dimension=skill.dimension,
        status="published",
        published_at=timezone.now(),
    )
    attempt = SkillAttempt.objects.create(
        owner=owner,
        assessment=assessment,
        request_id=uuid.uuid4(),
        state="submitted",
        deadline=timezone.now(),
        submitted_at=timezone.now(),
        questions=[],
        result={},
    )
    return SkillEvidence.objects.create(
        owner=owner,
        skill=skill,
        dimension=skill.dimension,
        attempt=attempt,
        score_percent=score,
        question_count=5,
        earned_at=timezone.now(),
    )


def passport(campus):
    return data(
        post(
            api(campus["student"]),
            "skill-passports",
            {"headline": "Student portfolio", "bio": "Private profile text"},
        ),
        201,
    )


def evidence(campus, kind="skill_assessment", source=None):
    source = source or earn(campus)
    book = passport(campus)
    claim = data(
        post(
            api(campus["student"]),
            "skill-evidence",
            {
                "passport_id": book["id"],
                "request_id": str(uuid.uuid4()),
                "institution_id": campus["institution"]["id"],
                "kind": kind,
                "source_id": str(source.pk),
                "title": "Reviewed learning artifact",
            },
        ),
        201,
    )
    return book, claim


def verify(campus, claim, decision="verified", key=None):
    return data(
        post(
            api(campus["reviewer"]),
            "skill-evidence/" + claim["id"] + "/verify",
            {
                "request_id": key or str(uuid.uuid4()),
                "cohort_id": campus["cohort"]["id"],
                "decision": decision,
                "reason": "I reviewed the submitted artifact and its stated provenance.",
                "valid_for_days": 30,
            },
        )
    )


def test_tenant_registration_approval_and_no_self_admin(campus):
    applicant = api(campus["student"])
    pending = data(
        post(
            applicant,
            "institutions",
            {"name": "Pending institution", "code": "pending-inst"},
        ),
        201,
    )
    assert (
        post(
            applicant, "institutions/" + pending["id"] + "/status", {"active": True}
        ).status_code
        == 403
    )
    assert (
        post(
            applicant,
            "institutions/" + pending["id"] + "/departments",
            {"name": "CS", "code": "cs"},
        ).status_code
        == 404
    )
    assert not InstitutionMembership.objects.filter(
        institution_id=pending["id"]
    ).exists()
    assert api().get("/api/v1/institutions").status_code == 401


def test_nested_tenant_structure_crud_and_fk_isolation(campus):
    owner = api(campus["author"])
    foreign_owner = user("foreign-owner@campus.example")
    second = data(
        post(
            api(foreign_owner),
            "institutions",
            {"name": "Other institution", "code": "other-inst"},
        ),
        201,
    )
    assert (
        post(
            api(campus["admin"]),
            "institutions/" + second["id"] + "/status",
            {"active": True},
        ).status_code
        == 200
    )
    foreign_department = data(
        post(
            api(foreign_owner),
            "institutions/" + second["id"] + "/departments",
            {"name": "CS", "code": "cs"},
        ),
        201,
    )
    assert (
        owner.get("/api/v1/institutions/" + second["id"] + "/departments").status_code
        == 404
    )
    assert (
        post(
            owner,
            campus["root"] + "programs",
            {
                "name": "Forged",
                "code": "forged",
                "department": foreign_department["id"],
            },
        ).status_code
        == 400
    )
    path = "/api/v1/" + campus["root"] + "departments/" + campus["department"]["id"]
    assert (
        data(owner.patch(path, {"name": "Updated department"}, format="json"))["name"]
        == "Updated department"
    )
    assert owner.delete(path).status_code == 409
    assert (
        api(campus["student"])
        .patch(path, {"name": "Forged"}, format="json")
        .status_code
        == 404
    )


def test_membership_consent_acceptance_and_cross_tenant_enrollment(campus):
    target = user("new-student@campus.example")
    owner = api(campus["author"])
    invite_row = data(
        post(
            owner,
            "institution-memberships",
            {
                "institution_id": campus["institution"]["id"],
                "user_id": str(target.pk),
                "role": "student",
            },
        ),
        201,
    )
    assert (
        invite_row["status"] == "invited" and invite_row["share_learning_data"] is False
    )
    assert (
        post(
            owner,
            "cohort-memberships",
            {"cohort_id": campus["cohort"]["id"], "membership_id": invite_row["id"]},
        ).status_code
        == 404
    )
    assert (
        post(
            api(campus["reviewer"]),
            "institution-memberships/" + invite_row["id"] + "/accept",
            {"share_learning_data": True, "share_readiness_data": True},
        ).status_code
        == 404
    )
    data(
        post(
            api(target),
            "institution-memberships/" + invite_row["id"] + "/accept",
            {"share_learning_data": False, "share_readiness_data": False},
        )
    )
    assert (
        post(
            owner,
            "cohort-memberships",
            {"cohort_id": campus["cohort"]["id"], "membership_id": invite_row["id"]},
        ).status_code
        == 201
    )
    owner_member = InstitutionMembership.objects.get(
        institution_id=campus["institution"]["id"], role="institution_admin"
    )
    assert (
        post(
            owner, "institution-memberships/" + str(owner_member.pk) + "/revoke"
        ).status_code
        == 409
    )


def test_faculty_scope_consent_withdrawal_and_feedback(campus):
    faculty, student = api(campus["reviewer"]), api(campus["student"])
    assert data(faculty.get("/api/v1/faculty/dashboard"))["students"] == 1
    assert (
        data(faculty.get("/api/v1/faculty/students"))["results"][0]["full_name"]
        == campus["student"].full_name
    )
    path = (
        "/api/v1/faculty/students/"
        + str(campus["student"].pk)
        + "/progress?cohort_id="
        + campus["cohort"]["id"]
    )
    result = data(faculty.get(path))
    assert result["readiness"] is not None
    InstitutionMembership.objects.filter(pk=campus["student_membership"]["id"]).update(
        share_readiness_data=False
    )
    assert data(faculty.get(path))["readiness"] is None
    assert [row["subject_id"] for row in result["subjects"]] == [
        str(campus["subject"].pk)
    ]
    body = {
        "request_id": str(uuid.uuid4()),
        "cohort_id": campus["cohort"]["id"],
        "student_id": str(campus["student"].pk),
        "text": "Practise the next approved topic.",
    }
    first = data(post(faculty, "faculty/feedback", body), 201)
    assert data(post(faculty, "faculty/feedback", body))["id"] == first["id"]
    assert data(student.get("/api/v1/faculty/feedback"))["count"] == 1
    assert (
        student.patch(
            "/api/v1/institution-memberships/"
            + campus["student_membership"]["id"]
            + "/consent",
            {"share_learning_data": False, "share_readiness_data": False},
            format="json",
        ).status_code
        == 200
    )
    assert faculty.get(path).status_code == 404
    assert data(faculty.get("/api/v1/faculty/feedback"))["count"] == 0
    assert data(student.get("/api/v1/faculty/feedback"))["count"] == 1
    assert api(campus["admin"]).get(path).status_code == 403


def test_faculty_assignment_revocation_takes_effect(campus):
    faculty = api(campus["reviewer"])
    assert data(faculty.get("/api/v1/faculty/cohorts"))["count"] == 1
    assignment = CohortMembership.objects.get(
        cohort_id=campus["cohort"]["id"],
        membership_id=campus["faculty_membership"]["id"],
    )
    assert (
        post(
            api(campus["author"]),
            "cohort-memberships",
            {
                "cohort_id": campus["cohort"]["id"],
                "membership_id": campus["faculty_membership"]["id"],
                "is_active": False,
            },
        ).status_code
        == 200
    )
    assert data(faculty.get("/api/v1/faculty/cohorts"))["count"] == 0
    assert (
        faculty.get(
            "/api/v1/cohorts/" + campus["cohort"]["id"] + "/reports"
        ).status_code
        == 404
    )
    assert assignment.pk


def test_cohort_readiness_suppression_and_consented_aggregation(campus):
    faculty = api(campus["reviewer"])
    path = (
        "/api/v1/institutions/"
        + campus["institution"]["id"]
        + "/cohorts/"
        + campus["cohort"]["id"]
        + "/readiness"
    )
    first = data(faculty.get(path))
    assert first["suppressed"] is True and first["mean_readiness_percent"] is None
    earn(campus)
    for index in range(4):
        learner = user("cohort-" + str(index) + "@campus.example")
        invite(campus, learner)
        earn(campus, owner=learner)
    result = data(faculty.get(path))
    assert result["suppressed"] is False
    assert result["consenting_students"] == 5
    assert result["mean_readiness_percent"] == 100
    assert result["mean_evidence_coverage_percent"] == 100
    assert "student_id" not in str(result)
    assert (
        faculty.get(
            "/api/v1/institutions/"
            + str(uuid.uuid4())
            + "/cohorts/"
            + campus["cohort"]["id"]
            + "/readiness"
        ).status_code
        == 404
    )


def test_learning_path_is_private_idempotent_and_evidence_gated(campus):
    student = api(campus["student"])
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
    body = {"request_id": str(uuid.uuid4()), "gap_report_id": gap["id"]}
    path = data(post(student, "learning-paths", body), 201)
    assert data(post(student, "learning-paths", body), 201)["id"] == path["id"]
    step = path["steps"][0]
    progress_body = {
        "request_id": str(uuid.uuid4()),
        "revision": path["revision"],
        "step_id": step["id"],
        "status": "completed",
    }
    assert (
        post(
            student, "learning-paths/" + path["id"] + "/progress", progress_body
        ).status_code
        == 400
    )
    earn(campus)
    result = data(
        post(student, "learning-paths/" + path["id"] + "/progress", progress_body)
    )
    assert result["summary"]["completed_steps"] == 1
    assert (
        data(
            post(student, "learning-paths/" + path["id"] + "/progress", progress_body)
        )["revision"]
        == result["revision"]
    )
    assert (
        api(campus["reviewer"]).get("/api/v1/learning-paths/" + path["id"]).status_code
        == 404
    )
    assert (
        post(
            student,
            "learning-paths/" + path["id"] + "/progress",
            {**progress_body, "request_id": str(uuid.uuid4())},
        ).status_code
        == 409
    )


def test_passport_verification_privacy_self_review_and_forged_source(campus):
    book, claim = evidence(campus)
    student = api(campus["student"])
    assert claim["status"] == "submitted"
    body = {
        "request_id": str(uuid.uuid4()),
        "cohort_id": campus["cohort"]["id"],
        "decision": "verified",
        "reason": "My own claim.",
    }
    assert (
        post(student, "skill-evidence/" + claim["id"] + "/verify", body).status_code
        == 403
    )
    other = earn(campus, owner=campus["author"])
    assert (
        post(
            student,
            "skill-evidence",
            {
                "passport_id": book["id"],
                "request_id": str(uuid.uuid4()),
                "institution_id": campus["institution"]["id"],
                "kind": "skill_assessment",
                "source_id": str(other.pk),
                "title": "Forged",
            },
        ).status_code
        == 404
    )
    assert (
        api(campus["admin"]).get("/api/v1/skill-evidence/" + claim["id"]).status_code
        == 404
    )
    result = verify(campus, claim)
    assert result["status"] == "verified"
    assert len(result["verifications"]) == 1
    assert "token_hash" not in result


def test_share_links_are_opt_in_revocable_hashed_and_do_not_leak(campus):
    book, claim = evidence(campus)
    verify(campus, claim)
    student = api(campus["student"])
    body = {
        "request_id": str(uuid.uuid4()),
        "evidence_ids": [claim["id"]],
        "expires_in_days": 7,
        "include_profile": False,
    }
    shared = data(
        post(student, "skill-passports/" + book["id"] + "/share-links", body), 201
    )
    again = data(
        post(student, "skill-passports/" + book["id"] + "/share-links", body), 201
    )
    assert again["share_url"] == shared["share_url"]
    record = PassportShareLink.objects.get(pk=shared["id"])
    assert shared["share_url"].split("/")[-1] not in record.token_hash
    public = api().get(shared["share_url"])
    result = data(public)
    assert result["profile"] is None
    for private in [
        campus["student"].email,
        "Private profile text",
        "answer_index",
        "storage_key",
        "source_snapshot",
    ]:
        assert private not in public.content.decode()
    assert public["Cache-Control"] == "private, no-store"
    assert (
        student.delete(
            "/api/v1/skill-passports/" + book["id"] + "/share-links/" + shared["id"]
        ).status_code
        == 204
    )
    assert api().get(shared["share_url"]).status_code == 404


def test_source_revocation_or_owner_withdrawal_invalidates_public_sharing(campus):
    book, claim = evidence(campus)
    verify(campus, claim)
    shared = data(
        post(
            api(campus["student"]),
            "skill-passports/" + book["id"] + "/share-links",
            {"request_id": str(uuid.uuid4()), "evidence_ids": [claim["id"]]},
        ),
        201,
    )
    assert api().get(shared["share_url"]).status_code == 200
    verify(campus, claim, decision="revoked")
    assert api().get(shared["share_url"]).status_code == 404
    assert (
        post(
            api(campus["student"]), "skill-evidence/" + claim["id"] + "/withdraw"
        ).status_code
        == 200
    )
    assert (
        api(campus["reviewer"]).get("/api/v1/skill-evidence/" + claim["id"]).status_code
        == 404
    )


def test_certificate_source_generation_fence_and_artifact_scope(campus):
    from documents.models import Document

    doc = Document.objects.create(
        owner=campus["student"],
        name="Private certificate.pdf",
        storage_key="private/secret.pdf",
        file_type="pdf",
        size=10,
        sha256="a" * 64,
        state="completed",
        scan_status="clean",
    )
    book, claim = evidence(campus, kind="certificate", source=doc)
    verify(campus, claim)
    faculty = api(campus["reviewer"])
    assert data(faculty.get("/api/v1/skill-evidence/" + claim["id"] + "/artifact"))[
        "details"
    ]["document_id"] == str(doc.pk)
    shared = data(
        post(
            api(campus["student"]),
            "skill-passports/" + book["id"] + "/share-links",
            {"request_id": str(uuid.uuid4()), "evidence_ids": [claim["id"]]},
        ),
        201,
    )
    doc.generation = uuid.uuid4()
    doc.save()
    assert api().get(shared["share_url"]).status_code == 404
    assert (
        faculty.get("/api/v1/skill-evidence/" + claim["id"] + "/artifact").status_code
        == 400
    )


def test_rejected_or_unverified_claim_cannot_be_shared(campus):
    book, claim = evidence(campus)
    assert (
        post(
            api(campus["student"]),
            "skill-passports/" + book["id"] + "/share-links",
            {"request_id": str(uuid.uuid4()), "evidence_ids": [claim["id"]]},
        ).status_code
        == 400
    )
    verify(campus, claim, decision="rejected")
    assert (
        post(
            api(campus["student"]),
            "skill-passports/" + book["id"] + "/share-links",
            {"request_id": str(uuid.uuid4()), "evidence_ids": [claim["id"]]},
        ).status_code
        == 400
    )


def test_institution_disable_removes_faculty_access_and_credential_publication(campus):
    book, claim = evidence(campus)
    verify(campus, claim)
    shared = data(
        post(
            api(campus["student"]),
            "skill-passports/" + book["id"] + "/share-links",
            {"request_id": str(uuid.uuid4()), "evidence_ids": [claim["id"]]},
        ),
        201,
    )
    assert (
        post(
            api(campus["admin"]),
            "institutions/" + campus["institution"]["id"] + "/status",
            {"active": False},
        ).status_code
        == 200
    )
    assert api(campus["reviewer"]).get("/api/v1/faculty/dashboard").status_code == 403
    assert api().get(shared["share_url"]).status_code == 404


def test_reinvitation_does_not_restore_assignments_or_consent(campus):
    target = campus["student"]
    membership_id = campus["student_membership"]["id"]
    data(post(api(target), "institution-memberships/" + membership_id + "/revoke"))
    invitation = data(
        post(
            api(campus["author"]),
            "institution-memberships",
            {
                "institution_id": campus["institution"]["id"],
                "user_id": str(target.pk),
                "role": "mentor",
            },
        ),
        201,
    )
    assert invitation["id"] == membership_id
    assert invitation["status"] == "invited"
    assert invitation["accepted_at"] is None
    assert not invitation["share_learning_data"]
    assert not CohortMembership.objects.filter(
        membership_id=membership_id, is_active=True
    ).exists()
    data(
        post(
            api(target),
            "institution-memberships/" + membership_id + "/accept",
            {
                "share_learning_data": False,
                "share_readiness_data": False,
            },
        )
    )
    assert data(api(target).get("/api/v1/faculty/cohorts"))["count"] == 0


def test_deleted_certificate_is_a_private_tombstone_not_a_blocked_deletion(campus):
    from documents.models import Document
    from portfolio.models import PassportEvidence
    from portfolio.passports import source_valid

    doc = Document.objects.create(
        owner=campus["student"],
        name="certificate.pdf",
        storage_key="private/certificate.pdf",
        file_type="pdf",
        size=10,
        sha256="b" * 64,
        state="completed",
        scan_status="clean",
    )
    book, claim = evidence(campus, kind="certificate", source=doc)
    verify(campus, claim)
    shared = data(
        post(
            api(campus["student"]),
            "skill-passports/" + book["id"] + "/share-links",
            {
                "request_id": str(uuid.uuid4()),
                "evidence_ids": [claim["id"]],
            },
        ),
        201,
    )
    doc.delete()
    row = PassportEvidence.objects.get(pk=claim["id"])
    assert row.document_id is None and not source_valid(row)
    assert api().get(shared["share_url"]).status_code == 404
    assert (
        api(campus["reviewer"])
        .get("/api/v1/skill-evidence/" + claim["id"] + "/artifact")
        .status_code
        == 400
    )


def test_learning_path_checks_transitive_prerequisites_and_expiry(campus):
    from skills.models import SkillRelationship

    foundation = IndustrySkill.objects.create(
        name="Foundations", dimension="technical", is_active=True
    )
    middle = IndustrySkill.objects.create(
        name="Intermediate dependency", dimension="technical", is_active=True
    )
    SkillRelationship.objects.create(
        skill=campus["skill"], related_skill=middle, kind="prerequisite"
    )
    SkillRelationship.objects.create(
        skill=middle, related_skill=foundation, kind="prerequisite"
    )
    earn(campus)
    earn(campus, skill=middle)
    student = api(campus["student"])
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
    path = data(
        post(
            student,
            "learning-paths",
            {
                "request_id": str(uuid.uuid4()),
                "gap_report_id": gap["id"],
            },
        ),
        201,
    )
    assert len(path["steps"]) == 3
    target = next(
        item for item in path["steps"] if item["skill_id"] == str(campus["skill"].pk)
    )
    body = {
        "request_id": str(uuid.uuid4()),
        "revision": path["revision"],
        "step_id": target["id"],
        "status": "completed",
    }
    endpoint = "learning-paths/" + path["id"] + "/progress"
    assert post(student, endpoint, body).status_code == 400
    foundation_evidence = earn(campus, skill=foundation)
    result = data(post(student, endpoint, body))
    assert result["summary"]["completed_steps"] >= 1
    foundation_evidence.earned_at = timezone.now() - timedelta(days=91)
    foundation_evidence.save()
    current = data(student.get("/api/v1/learning-paths/" + path["id"]))
    assert current["summary"]["completed_steps"] == 0


def test_project_claim_requires_independent_review_and_fences_attachments(campus):
    from coursework.models import Feedback, Project, Submission
    from documents.models import Document
    from portfolio.models import PassportEvidence
    from portfolio.passports import source_valid

    project = Project.objects.create(
        owner=campus["author"], title="Reviewed project", instructions="Build it."
    )
    submission = Submission.objects.create(
        owner=campus["student"],
        project=project,
        request_id=uuid.uuid4(),
        status="reviewed",
        submitted_at=timezone.now(),
        text="Private project solution",
        document_snapshot=[],
    )
    doc = Document.objects.create(
        owner=campus["student"],
        name="project.pdf",
        storage_key="private/project.pdf",
        file_type="pdf",
        size=10,
        sha256="c" * 64,
        state="completed",
        scan_status="clean",
    )
    submission.documents.add(doc)
    submission.document_snapshot = [
        {"id": str(doc.pk), "generation": str(doc.generation)}
    ]
    submission.save()
    Feedback.objects.create(
        submission=submission,
        actor=campus["reviewer"],
        request_id=uuid.uuid4(),
        kind="human",
        state="completed",
        submission_revision=1,
        deadline=timezone.now(),
        score=80,
        text="Reviewed.",
    )
    _, claim = evidence(campus, kind="project", source=submission)
    verify(campus, claim)
    row = PassportEvidence.objects.get(pk=claim["id"])
    assert source_valid(row)
    doc.generation = uuid.uuid4()
    doc.save()
    assert not source_valid(PassportEvidence.objects.get(pk=row.pk))


def test_share_expiry_profile_opt_in_and_cross_owner_revoke(campus):
    book, claim = evidence(campus)
    key = str(uuid.uuid4())
    first = verify(campus, claim, key=key)
    assert len(verify(campus, claim, key=key)["verifications"]) == len(
        first["verifications"]
    )
    shared = data(
        post(
            api(campus["student"]),
            "skill-passports/" + book["id"] + "/share-links",
            {
                "request_id": str(uuid.uuid4()),
                "evidence_ids": [claim["id"]],
                "include_profile": True,
            },
        ),
        201,
    )
    assert (
        data(api().get(shared["share_url"]))["profile"]["bio"] == "Private profile text"
    )
    assert (
        api(campus["author"])
        .delete(
            "/api/v1/skill-passports/" + book["id"] + "/share-links/" + shared["id"]
        )
        .status_code
        == 404
    )
    assert api().get(shared["share_url"] + "tampered").status_code == 404
    PassportShareLink.objects.filter(pk=shared["id"]).update(
        expires_at=timezone.now() - timedelta(seconds=1)
    )
    assert api().get(shared["share_url"]).status_code == 404


def test_course_claim_tracks_current_reviewed_curriculum(campus):
    from portfolio.models import PassportEvidence
    from portfolio.passports import source_valid
    from student_tools.models import (
        Course,
        CourseEnrollment,
        CourseLesson,
        LessonProgress,
    )

    course = Course.objects.create(
        subject=campus["subject"],
        created_by=campus["author"],
        title="Reviewed course",
        slug="reviewed-course",
        status="published",
    )
    lesson = CourseLesson.objects.create(
        course=course, content_version=campus["version"], title="First lesson"
    )
    enrollment = CourseEnrollment.objects.create(owner=campus["student"], course=course)
    LessonProgress.objects.create(
        enrollment=enrollment,
        lesson=lesson,
        completed=True,
        completed_at=timezone.now(),
    )
    _, claim = evidence(campus, kind="course", source=enrollment)
    verify(campus, claim)
    assert source_valid(PassportEvidence.objects.get(pk=claim["id"]))
    CourseLesson.objects.create(
        course=course, content_version=campus["version"], title="New required lesson"
    )
    assert not source_valid(PassportEvidence.objects.get(pk=claim["id"]))


def test_cohort_subject_accuracy_requires_separate_consent_and_five_learners(campus):
    from assessments.models import PracticeAnswer, Question

    question = Question.objects.create(
        topic=campus["topic"],
        author=campus["author"],
        kind="mcq",
        difficulty="beginner",
        text="A reviewed question",
        correct_answer=0,
    )
    learners = [campus["student"]]
    for index in range(4):
        learner = user(f"subject-{index}@campus.example")
        invite(campus, learner)
        learners.append(learner)
    for learner in learners:
        PracticeAnswer.objects.create(
            owner=learner,
            question=question,
            topic=campus["topic"],
            request_id=uuid.uuid4(),
            answer=0,
            correct=True,
        )
    endpoint = "/api/v1/cohorts/" + campus["cohort"]["id"] + "/reports"
    result = data(api(campus["reviewer"]).get(endpoint))["subject_performance"][0]
    assert result["accuracy_percent"] == 100 and result["measured_students"] == 5
    InstitutionMembership.objects.filter(pk=campus["student_membership"]["id"]).update(
        share_learning_data=False
    )
    result = data(api(campus["reviewer"]).get(endpoint))["subject_performance"][0]
    assert result["suppressed"] and result["accuracy_percent"] is None
    assert result["answers"] is None and result["measured_students"] is None
