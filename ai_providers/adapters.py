import base64
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from dataclasses import dataclass

from django.conf import settings


@dataclass(frozen=True)
class Event:
    kind: str
    text: str = ""
    input_tokens: int | None = None
    output_tokens: int | None = None


class ProviderError(Exception):
    def __init__(
        self, code="provider_error", retryable=False, fallback=True, usage=None
    ):
        self.code, self.retryable, self.fallback = code, retryable, fallback
        self.usage = usage
        super().__init__(code)


def normalize_error(exc):
    status = getattr(exc, "status_code", None) or getattr(exc, "code", None)
    if isinstance(status, int):
        if status in (408, 429) or status >= 500:
            return ProviderError("provider_busy", retryable=True)
        if status in (401, 403):
            return ProviderError("provider_authentication")
        if status == 404:
            return ProviderError("model_unavailable")
        return ProviderError("provider_request_rejected")
    if isinstance(exc, (TimeoutError, ConnectionError)) or any(
        term in type(exc).__name__.lower()
        for term in ("timeout", "connection", "transport")
    ):
        return ProviderError("provider_timeout", retryable=True)
    return ProviderError("provider_error")


class Adapter(ABC):
    def __init__(self, model):
        self.model = model
        self.key = settings.AI_PROVIDER_KEYS.get(model.provider.code, "")
        if not self.key:
            raise ProviderError("provider_not_configured")

    @abstractmethod
    def stream(self, system: str, messages: list[dict]) -> AsyncIterator[Event]:
        """Yield text deltas followed by exactly one terminal usage event."""

    @abstractmethod
    async def available(self) -> bool:
        """Check model availability using the provider's read-only metadata API."""


class OpenAIAdapter(Adapter):
    async def stream(self, system, messages):
        from openai import AsyncOpenAI

        async with AsyncOpenAI(
            api_key=self.key, timeout=self.model.timeout_seconds, max_retries=0
        ) as client:
            stream = await client.responses.create(
                model=self.model.model_id,
                instructions=system,
                input=[{'role': message['role'], 'content': ([{'type': 'input_text', 'text': message['content']}] +
                    [{'type': 'input_image', 'image_url': value} for value in message['images']]) if message.get('images') else message['content']} for message in messages],
                max_output_tokens=self.model.max_output_tokens,
                stream=True,
                store=False,
                **self.model.parameters,
            )
            async with stream:
                async for event in stream:
                    if event.type == "response.output_text.delta":
                        yield Event("delta", event.delta)
                    elif event.type == "response.refusal.delta":
                        raise ProviderError("content_blocked", fallback=False)
                    elif event.type == "response.completed":
                        usage = event.response.usage
                        yield Event(
                            "done",
                            input_tokens=usage.input_tokens if usage else None,
                            output_tokens=usage.output_tokens if usage else None,
                        )
                    elif event.type in (
                        "error",
                        "response.failed",
                        "response.incomplete",
                    ):
                        response = getattr(event, "response", None)
                        usage = getattr(response, "usage", None)
                        measured = (
                            Event(
                                "done",
                                input_tokens=usage.input_tokens,
                                output_tokens=usage.output_tokens,
                            )
                            if usage
                            else None
                        )
                        raise ProviderError(
                            "provider_incomplete", fallback=False, usage=measured
                        )

    async def available(self):
        from openai import AsyncOpenAI

        async with AsyncOpenAI(
            api_key=self.key, timeout=self.model.timeout_seconds, max_retries=0
        ) as client:
            await client.models.retrieve(self.model.model_id)
        return True


class AnthropicAdapter(Adapter):
    async def stream(self, system, messages):
        from anthropic import AsyncAnthropic

        async with AsyncAnthropic(
            api_key=self.key, timeout=self.model.timeout_seconds, max_retries=0
        ) as client:
            async with client.messages.stream(
                model=self.model.model_id,
                system=system,
                messages=[{'role': message['role'], 'content': ([{'type': 'text', 'text': message['content']}] +
                    [{'type': 'image', 'source': {'type': 'base64', 'media_type': 'image/png', 'data': value.split(',', 1)[1]}} for value in message['images']]) if message.get('images') else message['content']} for message in messages],
                max_tokens=self.model.max_output_tokens,
                **self.model.parameters,
            ) as stream:
                async for text in stream.text_stream:
                    yield Event("delta", text)
                message = await stream.get_final_message()
                usage = message.usage
                measured = Event(
                    "done",
                    input_tokens=usage.input_tokens,
                    output_tokens=usage.output_tokens,
                )
                if message.stop_reason != "end_turn":
                    raise ProviderError(
                        "content_blocked"
                        if message.stop_reason == "refusal"
                        else "provider_incomplete",
                        fallback=False,
                        usage=measured,
                    )
                # Cache-specific pricing is deliberately not guessed; no cache controls sent.
                yield Event(
                    "done",
                    input_tokens=usage.input_tokens,
                    output_tokens=usage.output_tokens,
                )

    async def available(self):
        from anthropic import AsyncAnthropic

        async with AsyncAnthropic(
            api_key=self.key, timeout=self.model.timeout_seconds, max_retries=0
        ) as client:
            await client.models.retrieve(self.model.model_id)
        return True


class GeminiAdapter(Adapter):
    async def stream(self, system, messages):
        from google import genai
        from google.genai import types

        client = genai.Client(
            api_key=self.key,
            http_options=types.HttpOptions(
                timeout=self.model.timeout_seconds * 1000,
                retry_options=types.HttpRetryOptions(attempts=1),
            ),
        )
        async with client.aio as api:
            config = types.GenerateContentConfig(
                system_instruction=system,
                max_output_tokens=self.model.max_output_tokens,
                **self.model.parameters,
            )
            contents = [
                types.Content(
                    role="model" if m["role"] == "assistant" else "user",
                    parts=[types.Part.from_text(text=m["content"])] + [types.Part.from_bytes(data=base64.b64decode(value.split(',', 1)[1]), mime_type='image/png') for value in m.get('images', [])],
                )
                for m in messages
            ]
            usage = None
            finished = False
            stream = await api.models.generate_content_stream(
                model=self.model.model_id, contents=contents, config=config
            )
            async for chunk in stream:
                if chunk.prompt_feedback and chunk.prompt_feedback.block_reason:
                    block = str(
                        getattr(
                            chunk.prompt_feedback.block_reason,
                            "value",
                            chunk.prompt_feedback.block_reason,
                        )
                    )
                    if block not in ("BLOCK_REASON_UNSPECIFIED", "0"):
                        raise ProviderError("content_blocked", fallback=False)
                if chunk.text:
                    yield Event("delta", chunk.text)
                if chunk.usage_metadata:
                    usage = chunk.usage_metadata
                for candidate in chunk.candidates or []:
                    if candidate.finish_reason:
                        reason = str(
                            getattr(
                                candidate.finish_reason,
                                "value",
                                candidate.finish_reason,
                            )
                        )
                        if reason != "STOP":
                            raise ProviderError(
                                "content_blocked"
                                if reason
                                in ("SAFETY", "BLOCKLIST", "PROHIBITED_CONTENT")
                                else "provider_incomplete",
                                fallback=False,
                                usage=Event(
                                    "done",
                                    input_tokens=usage.prompt_token_count,
                                    output_tokens=(usage.candidates_token_count or 0)
                                    + (usage.thoughts_token_count or 0),
                                )
                                if usage
                                else None,
                            )
                        finished = True
            if not finished:
                raise ProviderError("provider_incomplete")
            yield Event(
                "done",
                input_tokens=usage.prompt_token_count if usage else None,
                output_tokens=(usage.candidates_token_count or 0)
                + (usage.thoughts_token_count or 0)
                if usage
                else None,
            )

    async def available(self):
        from google import genai
        from google.genai import types

        client = genai.Client(
            api_key=self.key,
            http_options=types.HttpOptions(timeout=self.model.timeout_seconds * 1000),
        )
        async with client.aio as api:
            await api.models.get(model=self.model.model_id)
        return True


ADAPTERS = {
    "openai": OpenAIAdapter,
    "anthropic": AnthropicAdapter,
    "gemini": GeminiAdapter,
}


def get_adapter(model):
    return ADAPTERS[model.provider.code](model)
