import asyncio
import uuid

from asgiref.sync import async_to_sync
from django.conf import settings
from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from ai_providers.adapters import ProviderError
from ai_providers.services import configured_routes, generate
from usage.services import complete_reservation, reserve

from .models import PromptTestResult, PromptVersion


def test_version(instance, actor, variables, question):
    if instance.status != "draft":
        raise ValidationError("Only drafts can be tested.")
    fingerprint = instance.fingerprint()
    system = instance.render(variables)
    routes = configured_routes(instance.template.task)
    if not routes:
        raise ValidationError("Configure an enabled model route for this task first.")
    request_id = uuid.uuid4()
    window = reserve(actor)
    successful = False

    async def invoke():
        parts = []
        async with asyncio.timeout(settings.AI_REQUEST_TIMEOUT_SECONDS):
            async for event in generate(
                routes,
                system,
                [{"role": "user", "content": question}],
                user_id=actor.pk,
                request_id=request_id,
                feature="prompt_test",
                prompt_id=instance.pk,
            ):
                if event.kind == "delta":
                    parts.append(event.text)
        return "".join(parts)

    try:
        output = async_to_sync(invoke)()
        with transaction.atomic():
            current = PromptVersion.objects.select_for_update().get(pk=instance.pk)
            if current.status != "draft" or current.fingerprint() != fingerprint:
                raise ValidationError(
                    "Prompt changed while testing; run the test again."
                )
            current.tested_at = timezone.now()
            current.tested_fingerprint = fingerprint
            current.test_request_id = request_id
            current.save(
                update_fields=[
                    "tested_at",
                    "tested_fingerprint",
                    "test_request_id",
                    "updated_at",
                ]
            )
            PromptTestResult.objects.create(
                version=current,
                tester=actor,
                request_id=request_id,
                fingerprint=fingerprint,
                variables=variables,
                question=question,
                answer=output,
            )
        successful = True
        return {
            "request_id": request_id,
            "answer": output,
            "tested_at": current.tested_at,
        }
    except (ProviderError, TimeoutError):
        raise ValidationError(
            "Prompt test failed. Check model availability and usage logs."
        ) from None
    finally:
        complete_reservation(window, successful)
