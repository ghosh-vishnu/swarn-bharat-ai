from collections import defaultdict

from django.db import connection
from django.db.models import Q
from rest_framework.exceptions import PermissionDenied, ValidationError

from careers.models import IndustrySkill

from .models import SkillRelationship


def lock_catalogue(actor=None):
    """One transaction lock serializes graph edits, publications and report snapshots."""
    if actor is not None:
        from coursework.services import lock_user

        current = lock_user(actor)
        if not current.is_active or current.status != "active":
            raise PermissionDenied("Account is not active.")
    # Lock the actor before the graph: audit foreign keys use the same user row.
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(%s)", [731927])


def validate_edge(skill, other, kind):
    if skill.pk == other.pk:
        raise ValidationError("A skill cannot depend on itself.")
    if not skill.is_active or not other.is_active:
        raise ValidationError("Both skills must be active.")
    if kind == "related":
        if SkillRelationship.objects.filter(
            skill=other, related_skill=skill, kind=kind
        ).exists():
            raise ValidationError("The reverse related-skill link already exists.")
        return
    edges = defaultdict(set)
    for source, target in (
        SkillRelationship.objects.filter(kind=kind)
        .values_list("skill_id", "related_skill_id")
        .iterator()
    ):
        edges[source].add(target)
    pending, seen = [other.pk], set()
    while pending:
        node = pending.pop()
        if node == skill.pk:
            raise ValidationError("This relationship creates a cycle.")
        if node not in seen:
            seen.add(node)
            if len(seen) > 5000:
                raise ValidationError(
                    "Dependency traversal exceeds the supported graph size."
                )
            pending.extend(edges[node] - seen)


def visible_learning_mappings():
    from knowledge.models import visible_topic_ids
    from student_tools.course_services import available_lessons

    from .models import SkillMapping

    return (
        SkillMapping.objects.filter(skill__is_active=True)
        .filter(
            Q(subject__is_active=True)
            | Q(topic_id__in=visible_topic_ids())
            | Q(
                course__status="published",
                course__subject__is_active=True,
                course__lessons__in=available_lessons(),
            )
        )
        .distinct()
    )


def learning_recommendations(skill_ids):
    rows = (
        visible_learning_mappings()
        .filter(skill_id__in=skill_ids)
        .select_related("subject", "topic", "course")
        .order_by("-importance", "id")
    )
    resources = defaultdict(list)
    for row in rows.iterator():
        key = str(row.skill_id)
        if len(resources[key]) >= 5:
            continue
        for kind in ["subject", "topic", "course"]:
            target = getattr(row, kind)
            if target:
                resources[key].append(
                    {
                        "type": kind,
                        "id": str(target.pk),
                        "title": getattr(target, "name", getattr(target, "title", "")),
                        "reason": "Admin-maintained skill mapping; completion alone does not establish proficiency.",
                    }
                )
    return resources


def learning_roadmap(gaps):
    missing = {row["skill_id"]: row for row in gaps if row["gap_status"] != "met"}
    prerequisites = defaultdict(set)
    for source, target in SkillRelationship.objects.filter(
        kind="prerequisite",
        skill__is_active=True,
        related_skill__is_active=True,
        skill_id__in=missing,
    ).values_list("skill_id", "related_skill_id"):
        prerequisites[str(source)].add(str(target))
    ordered, visited = [], set()

    def visit(key):
        if key in visited:
            return
        visited.add(key)
        for prerequisite in sorted(prerequisites[key]):
            if prerequisite in missing:
                visit(prerequisite)
        ordered.append(key)

    for key in sorted(
        missing,
        key=lambda key: (
            -missing[key]["importance"],
            -missing[key]["gap_percent"],
            key,
        ),
    ):
        visit(key)
    resources = learning_recommendations(ordered)
    names = {
        str(row.pk): row.name
        for row in IndustrySkill.objects.filter(
            pk__in={value for values in prerequisites.values() for value in values}
        )
    }
    return [
        {
            "position": index + 1,
            "skill_id": key,
            "skill_name": missing[key]["skill_name"],
            "required_level": missing[key]["required_level"],
            "reason": missing[key]["gap_status"],
            "prerequisites": [
                {
                    "id": item,
                    "name": names.get(item, "Unavailable"),
                    "included_in_role": item in {row["skill_id"] for row in gaps},
                }
                for item in sorted(prerequisites[key])
            ],
            "resources": resources[key],
        }
        for index, key in enumerate(ordered)
    ]
