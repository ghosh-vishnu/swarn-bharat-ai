from collections import defaultdict
from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal

from django.db import transaction
from django.db.models import F
from django.utils import timezone
from rest_framework.exceptions import ValidationError
from rest_framework.generics import get_object_or_404

from ai_tutor.services import Conflict
from careers.models import RoleSkillMapping
from careers.views import visible_roles
from coursework.services import fingerprint
from reporting.services import audit

from .graph import learning_roadmap, lock_catalogue
from .models import (
    CareerSimulation,
    ReadinessPolicy,
    ReadinessProfile,
    ReadinessScore,
    SkillEvidence,
    SkillGapReport,
)


def round_score(value):
    return float(Decimal(value).quantize(Decimal(".01"), rounding=ROUND_HALF_UP))


def role_requirement_signature(role):
    requirements = list(
        role.skill_mappings.order_by("id").values(
            "id",
            "skill_id",
            "skill__name",
            "skill__dimension",
            "skill__is_active",
            "required_level",
            "importance",
            "requirement",
        )
    )
    return fingerprint(
        {
            "role_id": role.pk,
            "name": role.name,
            "active": role.is_active,
            "category_id": role.category_id,
            "industry_id": role.industry_id,
            "category_active": role.category.is_active,
            "industry_active": role.industry.is_active,
            "requirements": requirements,
        }
    )


def policy_snapshot(policy):
    return {
        "id": str(policy.pk),
        "name": policy.name,
        "version": policy.version,
        "scoring_method": policy.scoring_method,
        "dimension_weights": policy.dimension_weights,
        "level_thresholds": policy.level_thresholds,
        "minimum_items_per_skill": policy.minimum_items_per_skill,
        "evidence_max_age_days": policy.evidence_max_age_days,
        "approved_at": policy.approved_at.isoformat(),
        "approver_id": str(policy.approver_id),
        "accepted_evidence": "independently_reviewed_objective_skill_assessment",
        "assurance": "unproctored",
        "selection": "latest_qualifying_evidence_per_skill",
    }


def qualifying_evidence(user, policy, now):
    return (
        SkillEvidence.objects.filter(
            owner=user,
            attempt__state="submitted",
            attempt__assessment__revoked=False,
            question_count__gte=policy.minimum_items_per_skill,
            earned_at__gte=now - timedelta(days=policy.evidence_max_age_days),
            earned_at__lte=now,
            skill__is_active=True,
            dimension=F("skill__dimension"),
        )
        .exclude(attempt__assessment__author=user)
        .exclude(attempt__assessment__reviewer=user)
        .exclude(attempt__assessment__reviewer__isnull=True)
        .exclude(attempt__assessment__author=F("attempt__assessment__reviewer"))
        .select_related("skill", "attempt__assessment")
        .order_by("skill_id", "-earned_at", "-created_at", "-id")
        .distinct("skill_id")
    )


def analyze_role(user, role, policy, now, all_evidence=None, *, build_roadmap=True):
    if role.skill_mappings.filter(skill__is_active=False).exists():
        raise ValidationError(
            "The role contains retired skill requirements; an administrator must update its mappings before scoring."
        )
    mappings = list(
        role.skill_mappings.filter(skill__is_active=True)
        .select_related("skill")
        .order_by("id")
    )
    if not mappings:
        raise ValidationError("The target role has no active skill requirements.")
    if len(mappings) > 200:
        raise ValidationError("Role exceeds the supported 200 skill requirements.")
    required_dimensions = {row.skill.dimension for row in mappings}
    if required_dimensions - set(policy.dimension_weights):
        raise ValidationError(
            "Approved policy does not cover all dimensions required by this role."
        )
    selected = {}
    for row in (
        all_evidence
        if all_evidence is not None
        else qualifying_evidence(user, policy, now)
    ):
        if row.skill_id not in selected:
            selected[row.skill_id] = row
    rows, evidence = [], []
    dimensions = defaultdict(
        lambda: {
            "weighted_achievement": Decimal(0),
            "weight": 0,
            "evidenced_weight": 0,
            "required_skills": 0,
            "measured_skills": 0,
        }
    )
    for mapping in mappings:
        if mapping.required_level not in policy.level_thresholds:
            raise ValidationError("Role requirement has an invalid proficiency level.")
        item = selected.get(mapping.skill_id)
        measured = item.score_percent if item else None
        threshold = Decimal(policy.level_thresholds[mapping.required_level])
        achieved = min(Decimal(100), measured * 100 / threshold) if item else Decimal(0)
        status = (
            "unknown"
            if item is None
            else "met"
            if measured >= threshold
            else "below_target"
        )
        level = None
        if measured is not None:
            for candidate in ["beginner", "intermediate", "advanced"]:
                if measured >= policy.level_thresholds[candidate]:
                    level = candidate
        row = {
            "skill_id": str(mapping.skill_id),
            "skill_name": mapping.skill.name,
            "dimension": mapping.skill.dimension,
            "required_level": mapping.required_level,
            "required_score_percent": int(threshold),
            "measured_score_percent": float(measured) if measured is not None else None,
            "current_level": level,
            "gap_status": status,
            "gap_percent": round_score(100 - achieved),
            "importance": mapping.importance,
            "requirement": mapping.requirement,
            "evidence_id": str(item.pk) if item else None,
            "evidence_earned_at": item.earned_at.isoformat() if item else None,
            "question_count": item.question_count if item else 0,
        }
        rows.append(row)
        dimension = dimensions[mapping.skill.dimension]
        dimension["weighted_achievement"] += achieved * mapping.importance
        dimension["weight"] += mapping.importance
        dimension["required_skills"] += 1
        if item:
            dimension["evidenced_weight"] += mapping.importance
            dimension["measured_skills"] += 1
            evidence.append(item)
    weighted_total, weighted_coverage, applied_weight = Decimal(0), Decimal(0), 0
    dimension_rows = []
    for name, configured_weight in policy.dimension_weights.items():
        dimension = dimensions[name]
        if not dimension["weight"]:
            dimension_rows.append(
                {
                    "dimension": name,
                    "configured_weight": configured_weight,
                    "applied": False,
                    "score_percent": None,
                    "coverage_percent": None,
                    "required_skills": 0,
                    "measured_skills": 0,
                }
            )
            continue
        score = dimension["weighted_achievement"] / dimension["weight"]
        coverage = Decimal(dimension["evidenced_weight"] * 100) / dimension["weight"]
        weighted_total += score * configured_weight
        weighted_coverage += coverage * configured_weight
        applied_weight += configured_weight
        dimension_rows.append(
            {
                "dimension": name,
                "configured_weight": configured_weight,
                "applied": True,
                "score_percent": round_score(score),
                "coverage_percent": round_score(coverage),
                "required_skills": dimension["required_skills"],
                "measured_skills": dimension["measured_skills"],
            }
        )
    report = {
        "method": "role_requirement_achievement_v1",
        "requirements_fingerprint": role_requirement_signature(role),
        "generated_at": now.isoformat(),
        "role": {
            "id": str(role.pk),
            "name": role.name,
            "industry_id": str(role.industry_id),
            "requirements_updated_at": role.updated_at.isoformat(),
        },
        "policy": policy_snapshot(policy),
        "skills": rows,
        "dimensions": dimension_rows,
        "score_percent": round_score(weighted_total / applied_weight),
        "evidence_coverage_percent": round_score(weighted_coverage / applied_weight),
        "status": "no_evidence"
        if not evidence
        else "partial_evidence"
        if len(evidence) < len(rows)
        else "assessed",
        "measured_skills": len(evidence),
        "required_skills": len(rows),
        "applied_dimension_weight": applied_weight,
        "formula": "Per skill: min(100, measured score / required threshold * 100); missing evidence contributes 0. Within a dimension use role importance weights. Combine applicable dimensions with approved policy weights, renormalized over role dimensions.",
        "limitations": [
            "Unknown skills are not assumed to be deficient; missing evidence contributes zero to a conservative readiness estimate.",
            "Evidence coverage is not statistical confidence or a placement probability.",
            "Objective assessment evidence is unproctored and does not certify practical competence.",
            "Excluded dimensions are not role requirements; applied weights are explicitly renormalized.",
            "This is an educational planning snapshot, not a hiring decision or employment guarantee.",
        ],
    }
    if build_roadmap:
        report["roadmap"] = learning_roadmap(rows)
    return report, evidence


def alternatives(user, role, policy, now, selected_evidence):
    role_skill_ids = set(
        role.skill_mappings.filter(skill__is_active=True).values_list(
            "skill_id", flat=True
        )
    )
    candidate_ids = (
        RoleSkillMapping.objects.filter(
            skill_id__in=role_skill_ids, role__in=visible_roles()
        )
        .exclude(role=role)
        .order_by("role_id")
        .values_list("role_id", flat=True)
        .distinct()[:50]
    )
    candidates = visible_roles().filter(pk__in=candidate_ids).order_by("id")
    result = []
    for candidate in candidates:
        try:
            report, _ = analyze_role(
                user, candidate, policy, now, selected_evidence, build_roadmap=False
            )
        except ValidationError:
            continue
        shared = len(
            role_skill_ids
            & {
                mapping.skill_id
                for mapping in candidate.skill_mappings.filter(skill__is_active=True)
            }
        )
        result.append(
            {
                "role": report["role"],
                "shared_required_skills": shared,
                "score_percent": report["score_percent"],
                "evidence_coverage_percent": report["evidence_coverage_percent"],
                "missing_or_below_target_skills": sum(
                    row["gap_status"] != "met" for row in report["skills"]
                ),
                "reason": "Shares mapped skills with the target role; compared using the same approved rubric and evidence cutoff.",
            }
        )
    result.sort(
        key=lambda item: (
            -item["score_percent"],
            -item["evidence_coverage_percent"],
            -item["shared_required_skills"],
            item["role"]["id"],
        )
    )
    return result[:5]


@transaction.atomic
def create_report(user, data, kind):
    lock_catalogue(user)
    model = {
        "gap": SkillGapReport,
        "readiness": ReadinessScore,
        "simulation": CareerSimulation,
    }[kind]
    signature = fingerprint(data)
    old = model.objects.filter(owner=user, request_id=data["request_id"]).first()
    if old:
        if old.payload_hash != signature:
            raise Conflict("Report request key was used with different settings.")
        return old
    policy = get_object_or_404(ReadinessPolicy, pk=data["policy_id"], status="approved")
    if policy.scoring_method != "role_requirement_achievement_v1":
        raise ValidationError("This rubric requires an unsupported scoring method.")
    profile = None
    if kind == "readiness":
        profile = get_object_or_404(ReadinessProfile, pk=data["profile_id"], owner=user)
        role = get_object_or_404(visible_roles(), pk=profile.role_id)
    else:
        role = get_object_or_404(visible_roles(), pk=data["role_id"])
    now = timezone.now()
    selected = list(qualifying_evidence(user, policy, now))
    report, evidence = analyze_role(user, role, policy, now, selected)
    fields = {
        "owner": user,
        "request_id": data["request_id"],
        "payload_hash": signature,
        "policy": policy,
        "report": report,
    }
    if profile:
        fields["profile"] = profile
    else:
        fields["role"] = role
    if kind == "simulation":
        fields["alternatives"] = alternatives(user, role, policy, now, selected)
        report["simulation_method"] = "evidence_based_rules_v1"
        report["alternatives_candidate_limit"] = 50
        report["limitations"].append(
            "Roadmap order follows mapped prerequisites and importance; no AI generation, labor-market forecast or duration prediction is claimed."
        )
    row = model.objects.create(**fields)
    row.evidence.set(evidence)
    audit(user, "skills." + kind + ".create", row)
    return row
