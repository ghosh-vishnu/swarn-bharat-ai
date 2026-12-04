import json
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import ValidationError
from rest_framework.generics import get_object_or_404

from ai_tutor.services import Conflict
from common.generation import collect, prepare
from knowledge.models import Topic, visible_topic_ids
from subscriptions.services import consume, refund

from .models import ProjectGeneration
from .serializers import ProjectSerializer
from .services import fingerprint, lock_user


def generate_project(user, data, request):
    signature = fingerprint(data)
    with transaction.atomic():
        lock_user(user)
        old = ProjectGeneration.objects.filter(
            owner=user, request_id=data["request_id"]
        ).first()
        if old:
            if old.payload_hash != signature:
                raise Conflict(
                    "Project generation key was used with different settings."
                )
            if old.state == "running" and old.deadline <= timezone.now():
                fail_generation(old.pk, "generation_expired")
                old.refresh_from_db()
            return old
        topic = (
            get_object_or_404(Topic, pk=data["topic_id"], pk__in=visible_topic_ids())
            if data.get("topic_id")
            else None
        )
        context = json.dumps(
            {
                "goal": data["goal"],
                "target_role": data["role"],
                "topic": topic.name if topic else None,
            },
            ensure_ascii=False,
        )
        variables = {
            "context": context,
            "language": data["language"],
            "level": data["difficulty"],
        }
        prompt, routes, system = prepare("project", variables)
        if len(system) + 4000 > max(route.model.max_context_chars for route in routes):
            raise ValidationError(
                "Project request exceeds the configured model context."
            )
        if (
            ProjectGeneration.objects.filter(
                owner=user, state="running", deadline__gt=timezone.now()
            ).count()
            >= settings.AI_MAX_CONCURRENT_CHATS
        ):
            raise Conflict("Too many project generations in progress.")
        consume(
            user,
            "project_generate",
            data["request_id"],
            subject=topic.subject_id if topic else None,
        )
        row = ProjectGeneration.objects.create(
            owner=user,
            request_id=data["request_id"],
            payload_hash=signature,
            deadline=timezone.now()
            + timedelta(seconds=settings.AI_REQUEST_TIMEOUT_SECONDS + 30),
        )
    try:
        text = collect(
            user,
            row.request_id,
            "project",
            variables,
            "Design a practical educational project matching the goal and difficulty. Return JSON only with title, description, instructions (concrete milestones, deliverables, validation steps), outcomes (list), rubric (list of {id,label,weight} with weights totaling 100). Do not invent external links, industry facts or certificates. Do not claim the project has been executed or reviewed.",
            expected_prompt_id=prompt.pk,
        )
        if len(text) > 50000:
            raise ValidationError("Generated project is too large.")
        try:
            value = json.loads(text)
        except (ValueError, TypeError):
            raise ValidationError("AI project output is not valid JSON.") from None
        if not isinstance(value, dict) or set(value) != {
            "title",
            "description",
            "instructions",
            "outcomes",
            "rubric",
        }:
            raise ValidationError("AI project output has an invalid schema.")
        serializer = ProjectSerializer(
            data={
                **value,
                "status": "draft",
                "difficulty": data["difficulty"],
                "topic": str(topic.pk) if topic else None,
                "resources": [],
            },
            context={"request": request},
        )
        serializer.is_valid(raise_exception=True)
        with transaction.atomic():
            active = lock_user(user)
            locked = ProjectGeneration.objects.select_for_update().get(pk=row.pk)
            if (
                not active.is_active
                or active.status != "active"
                or locked.state != "running"
                or locked.deadline <= timezone.now()
                or (topic and topic.pk not in visible_topic_ids())
            ):
                raise Conflict("Generation expired or source access changed.")
            project = serializer.save(owner=user, ai_generated=True)
            locked.project, locked.state = project, "completed"
            locked.save(update_fields=["project", "state", "updated_at"])
            return locked
    except Exception:
        fail_generation(row.pk, "project_generation_failed")
        raise


@transaction.atomic
def fail_generation(pk, code):
    owner_id = ProjectGeneration.objects.values_list("owner_id", flat=True).get(pk=pk)
    from django.contrib.auth import get_user_model

    user = get_user_model().objects.get(pk=owner_id)
    lock_user(user)
    row = ProjectGeneration.objects.select_for_update().get(pk=pk)
    if row.state == "running":
        row.state, row.error_code = "failed", code
        row.save(update_fields=["state", "error_code", "updated_at"])
        refund(user, "project_generate", row.request_id)
