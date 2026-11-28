import asyncio
import time

from asgiref.sync import sync_to_async
from django.conf import settings

from usage.models import UsageAttempt
from usage.services import calculate_cost

from .adapters import Event, ProviderError, get_adapter, normalize_error
from .models import TaskRoute


def configured_routes(task):
    return list(
        TaskRoute.objects.filter(
            task=task,
            is_active=True,
            model__is_active=True,
            model__provider__is_active=True,
            model__supports_streaming=True,
        )
        .select_related("model__provider")
        .order_by("priority", "id")[: settings.AI_MAX_FALLBACK_MODELS]
    )


def begin_attempt(model, user_id, request_id, feature, prompt_id):
    return UsageAttempt.objects.create(
        user_id=user_id,
        request_id=request_id,
        feature=feature,
        model=model,
        provider_code=model.provider.code,
        model_name=model.model_id,
        prompt_version_id=prompt_id,
        input_rate=model.input_cost_per_million,
        output_rate=model.output_cost_per_million,
        currency=model.currency,
    )


def finish_attempt(attempt, status, started, event=None, error=""):
    attempt.status = status
    attempt.error_code = error
    attempt.latency_ms = max(0, round((time.monotonic() - started) * 1000))
    if event:
        attempt.input_tokens = event.input_tokens
        attempt.output_tokens = event.output_tokens
    attempt.estimated_cost = calculate_cost(attempt)
    attempt.save()


async def generate(
    routes, system, messages, *, user_id, request_id, feature, prompt_id
):
    """Fallback/retry only before the first exposed text; log every upstream attempt."""
    if not routes:
        raise ProviderError("no_model_route")
    context_size = len(system) + sum(len(m["content"]) for m in messages)
    last_error = ProviderError("no_available_provider")
    for route in routes:
        model = route.model
        for retry in range(model.max_retries + 1):
            started, emitted, usage = time.monotonic(), False, None
            attempt = await sync_to_async(begin_attempt)(
                model, user_id, request_id, feature, prompt_id
            )
            stream = None
            try:
                if context_size > model.max_context_chars:
                    raise ProviderError("context_limit")
                adapter = get_adapter(model)
                stream = adapter.stream(system, messages)
                total_chars = 0
                async with asyncio.timeout(model.timeout_seconds):
                    async for event in stream:
                        if event.kind == "delta" and event.text:
                            if usage is not None:
                                raise ProviderError(
                                    "invalid_provider_protocol", fallback=False
                                )
                            total_chars += len(event.text)
                            if total_chars > settings.AI_MAX_RESPONSE_CHARS:
                                raise ProviderError("response_limit", fallback=False)
                            emitted = True
                            yield event
                        elif event.kind == "done":
                            if usage is not None or any(
                                value is not None
                                and (not isinstance(value, int) or value < 0)
                                for value in (event.input_tokens, event.output_tokens)
                            ):
                                raise ProviderError(
                                    "invalid_provider_usage", fallback=False
                                )
                            usage = event
                if not emitted or usage is None:
                    raise ProviderError("empty_or_incomplete_response", fallback=False)
                await sync_to_async(finish_attempt)(
                    attempt, "completed", started, usage
                )
                yield Event(
                    "done",
                    text=str(attempt.pk),
                    input_tokens=usage.input_tokens,
                    output_tokens=usage.output_tokens,
                )
                return
            except (asyncio.CancelledError, GeneratorExit):
                await asyncio.shield(
                    sync_to_async(finish_attempt)(
                        attempt, "cancelled", started, usage, "request_cancelled"
                    )
                )
                raise
            except Exception as exc:
                error = exc if isinstance(exc, ProviderError) else normalize_error(exc)
                if error.usage is not None:
                    usage = error.usage
                await sync_to_async(finish_attempt)(
                    attempt,
                    "partial" if emitted else "failed",
                    started,
                    usage,
                    error.code,
                )
                last_error = error
                if emitted or not error.fallback:
                    raise ProviderError(error.code, fallback=False) from None
                if not error.retryable or retry >= model.max_retries:
                    break
                await asyncio.sleep(
                    min(settings.AI_RETRY_BACKOFF_SECONDS * (2**retry), 5)
                )
            finally:
                if stream is not None:
                    await stream.aclose()
    raise last_error
