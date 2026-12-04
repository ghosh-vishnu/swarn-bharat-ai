from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import ValidationError
from rest_framework.generics import get_object_or_404

from ai_tutor.services import Conflict
from careers.models import IndustrySkill
from careers.views import visible_roles
from coursework.services import fingerprint
from reporting.services import audit
from skills.graph import learning_recommendations, lock_catalogue
from skills.models import SkillGapReport, SkillRelationship
from skills.reports import analyze_role, qualifying_evidence, role_requirement_signature

from .models import LearningPath, LearningPathStep, PathProgressEvent


def current_evidence(path):
    policy = path.source_report.policy
    if policy.status != "approved":
        return {}
    return {
        str(row.skill_id): row
        for row in qualifying_evidence(path.owner, policy, timezone.now())
    }


def step_satisfied(step, evidence, thresholds, dependencies=None, requirements=None):
    row = evidence.get(str(step.skill_id))
    if not row or row.score_percent < step.required_score_percent:
        return False
    if dependencies is None:
        steps = list(step.path.steps.all())
        dependencies = {str(item.skill_id): item.prerequisites for item in steps}
        requirements = {
            str(item.skill_id): item.required_score_percent for item in steps
        }
    pending, visited = list(step.prerequisites), set()
    while pending:
        key = pending.pop()
        if key in visited:
            continue
        visited.add(key)
        if key not in evidence or evidence[key].score_percent < requirements.get(
            key, thresholds["beginner"]
        ):
            return False
        pending.extend(dependencies.get(key, []))
    return True


@transaction.atomic
def create_path(user, values):
    lock_catalogue(user)
    signature = fingerprint(values)
    old = LearningPath.objects.filter(
        owner=user, request_id=values["request_id"]
    ).first()
    if old:
        if old.payload_hash != signature:
            raise Conflict("Learning-path request key was used with different data.")
        return old
    source = get_object_or_404(
        SkillGapReport.objects.select_related("policy", "role"),
        pk=values["gap_report_id"],
        owner=user,
        policy__status="approved",
    )
    role = get_object_or_404(visible_roles(), pk=source.role_id)
    report, _ = analyze_role(user, role, source.policy, timezone.now())
    levels = {row["skill_id"]: row["required_level"] for row in report["skills"]}
    dependencies, queue, seen = {}, list(levels), set()
    while queue:
        key = queue.pop()
        if key in seen:
            continue
        seen.add(key)
        if len(seen) > 200:
            raise ValidationError(
                "Learning path exceeds 200 skills including prerequisites."
            )
        edges = list(
            SkillRelationship.objects.filter(
                skill_id=key, kind="prerequisite"
            ).select_related("related_skill")
        )
        if any(not row.related_skill.is_active for row in edges):
            raise ValidationError(
                "A prerequisite is retired; ask an administrator to update the skill graph."
            )
        dependencies[key] = [str(row.related_skill_id) for row in edges]
        for required in dependencies[key]:
            levels.setdefault(required, "beginner")
            queue.append(required)
    ordered, visiting, visited = [], set(), set()

    def visit(key):
        if key in visiting:
            raise ValidationError("Skill graph contains a dependency cycle.")
        if key in visited:
            return
        visiting.add(key)
        for prerequisite in sorted(dependencies[key]):
            visit(prerequisite)
        visiting.remove(key)
        visited.add(key)
        ordered.append(key)

    for key in sorted(levels):
        visit(key)
    skills = {
        str(row.pk): row
        for row in IndustrySkill.objects.filter(pk__in=ordered, is_active=True)
    }
    resources = learning_recommendations(ordered)
    evidence = {
        str(row.skill_id): row
        for row in qualifying_evidence(user, source.policy, timezone.now())
    }
    path = LearningPath.objects.create(
        owner=user,
        request_id=values["request_id"],
        payload_hash=signature,
        source_report=source,
        snapshot=report,
    )
    for position, key in enumerate(ordered):
        step = LearningPathStep(
            path=path,
            skill=skills[key],
            title=skills[key].name,
            position=position,
            required_level=levels[key],
            required_score_percent=source.policy.level_thresholds[levels[key]],
            prerequisites=dependencies[key],
            resources=resources[key],
        )
        if step_satisfied(
            step,
            evidence,
            source.policy.level_thresholds,
            dependencies,
            {item: source.policy.level_thresholds[levels[item]] for item in ordered},
        ):
            step.status, step.evidence = "completed", evidence[key]
        step.save()
    audit(user, "learning_path.create", path)
    return path


@transaction.atomic
def update_path(user, pk, values):
    lock_catalogue(user)
    path = get_object_or_404(
        LearningPath.objects.select_related(
            "source_report__policy", "source_report__role"
        ),
        pk=pk,
        owner=user,
    )
    signature = fingerprint({"path": pk, **values})
    old = PathProgressEvent.objects.filter(
        owner=user, request_id=values["request_id"]
    ).first()
    if old:
        if old.payload_hash != signature:
            raise Conflict("Progress key was used for another update.")
        return path
    if path.revision != values["revision"]:
        raise Conflict("Learning path changed; reload its revision.")
    if (
        path.source_report.policy.status != "approved"
        or role_requirement_signature(path.source_report.role)
        != path.snapshot["requirements_fingerprint"]
    ):
        raise Conflict(
            "The rubric or role requirements changed. Generate a new learning path."
        )
    step = get_object_or_404(LearningPathStep, path=path, pk=values["step_id"])
    evidence = current_evidence(path)
    if values["status"] == "completed":
        if not step_satisfied(
            step, evidence, path.source_report.policy.level_thresholds
        ):
            raise ValidationError(
                "Completion requires current qualifying assessment evidence for this skill and its prerequisites."
            )
        step.evidence = evidence[str(step.skill_id)]
    step.status = values["status"]
    step.save(update_fields=["status", "evidence", "updated_at"])
    path.revision += 1
    path.save(update_fields=["revision", "updated_at"])
    PathProgressEvent.objects.create(
        owner=user, path=path, request_id=values["request_id"], payload_hash=signature
    )
    audit(
        user,
        "learning_path.progress",
        path,
        {"step_id": str(step.pk), "status": step.status},
    )
    return path
