from django.db import connection, transaction
from rest_framework.exceptions import ValidationError

from .models import Topic


@transaction.atomic
def save_taxonomy(model, data, instance=None):
    # One PostgreSQL transaction lock serializes graph mutations, including new nodes.
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(%s)", [737201])
    if instance:
        instance = model.objects.select_for_update().get(pk=instance.pk)
    else:
        instance = model()
    prerequisites = data.pop("prerequisites", None)
    for name, value in data.items():
        setattr(instance, name, value)
    if model is Topic:
        parent = (
            Topic.objects.get(pk=instance.parent_id) if instance.parent_id else None
        )
        seen = {instance.pk}
        while parent:
            if parent.pk in seen or parent.subject_id != instance.subject_id:
                raise ValidationError(
                    {
                        "parent": "Parent must belong to the same subject and cannot form a cycle."
                    }
                )
            seen.add(parent.pk)
            parent = parent.parent
        if (
            instance.pk
            and Topic.objects.filter(parent=instance)
            .exclude(subject_id=instance.subject_id)
            .exists()
        ):
            raise ValidationError(
                {"subject": "Move or remove child topics before changing the subject."}
            )
        if prerequisites is not None:
            graph = {
                node.pk: {dependency.pk for dependency in node.prerequisites.all()}
                for node in Topic.objects.prefetch_related("prerequisites")
            }
            graph[instance.pk] = {node.pk for node in prerequisites}
            for dependency in graph[instance.pk]:
                stack, visited = [dependency], set()
                while stack:
                    node = stack.pop()
                    if node == instance.pk:
                        raise ValidationError(
                            {"prerequisites": "Prerequisites cannot form a cycle."}
                        )
                    if node not in visited:
                        visited.add(node)
                        stack.extend(graph.get(node, set()))
    instance.save()
    if model is Topic and prerequisites is not None:
        instance.prerequisites.set(prerequisites)
    return instance
