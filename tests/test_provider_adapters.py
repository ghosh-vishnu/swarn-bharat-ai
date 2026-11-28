import json
from types import SimpleNamespace

import httpx2
import pytest
from asgiref.sync import async_to_sync

from ai_providers.adapters import (
    AnthropicAdapter,
    GeminiAdapter,
    OpenAIAdapter,
    ProviderError,
    normalize_error,
)


def config(provider):
    return SimpleNamespace(
        provider=SimpleNamespace(code=provider),
        model_id="configured-test-model",
        timeout_seconds=5,
        max_output_tokens=100,
        parameters={},
    )


def stream_bytes(events):
    return "".join("data: " + json.dumps(event) + "\n\n" for event in events).encode()


def collect(adapter):
    async def run():
        return [
            event
            async for event in adapter.stream(
                "Test system instruction",
                [{"role": "user", "content": "Test question"}],
            )
        ]

    return async_to_sync(run)()


def test_openai_sdk_real_sse_parsing_and_privacy(monkeypatch, settings):
    import openai

    settings.AI_PROVIDER_KEYS = {"openai": "test-only-key"}
    original = openai.AsyncOpenAI
    requests = []

    def handler(request):
        requests.append(json.loads(request.content))
        return httpx2.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=stream_bytes(
                [
                    {"type": "response.output_text.delta", "delta": "Hello"},
                    {
                        "type": "response.completed",
                        "response": {
                            "id": "r_test",
                            "status": "completed",
                            "usage": {
                                "input_tokens": 3,
                                "output_tokens": 4,
                                "total_tokens": 7,
                            },
                        },
                    },
                ]
            ),
        )

    monkeypatch.setattr(
        openai,
        "AsyncOpenAI",
        lambda **kwargs: original(
            **kwargs,
            http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(handler)),
        ),
    )
    events = collect(OpenAIAdapter(config("openai")))
    assert events[0].text == "Hello"
    assert events[-1].input_tokens == 3 and events[-1].output_tokens == 4
    assert (
        requests[0]["model"] == "configured-test-model"
        and requests[0]["store"] is False
    )


def test_anthropic_sdk_real_stream_and_final_usage(monkeypatch, settings):
    import anthropic

    settings.AI_PROVIDER_KEYS = {"anthropic": "test-only-key"}
    original = anthropic.AsyncAnthropic
    events = [
        {
            "type": "message_start",
            "message": {
                "id": "m_test",
                "type": "message",
                "role": "assistant",
                "model": "test",
                "content": [],
                "stop_reason": None,
                "usage": {"input_tokens": 2, "output_tokens": 0},
            },
        },
        {
            "type": "content_block_start",
            "index": 0,
            "content_block": {"type": "text", "text": ""},
        },
        {
            "type": "content_block_delta",
            "index": 0,
            "delta": {"type": "text_delta", "text": "Hello"},
        },
        {"type": "content_block_stop", "index": 0},
        {
            "type": "message_delta",
            "delta": {"stop_reason": "end_turn", "stop_sequence": None},
            "usage": {"output_tokens": 3},
        },
        {"type": "message_stop"},
    ]
    body = "".join(
        "event: " + event["type"] + "\ndata: " + json.dumps(event) + "\n\n"
        for event in events
    ).encode()
    transport = httpx2.MockTransport(
        lambda request: httpx2.Response(
            200, headers={"content-type": "text/event-stream"}, content=body
        )
    )
    monkeypatch.setattr(
        anthropic,
        "AsyncAnthropic",
        lambda **kwargs: original(
            **kwargs, http_client=httpx2.AsyncClient(transport=transport)
        ),
    )
    output = collect(AnthropicAdapter(config("anthropic")))
    assert output[0].text == "Hello"
    assert output[-1].input_tokens == 2 and output[-1].output_tokens == 3


@pytest.mark.parametrize("blocked", [False, True])
def test_gemini_sdk_real_sse_and_thinking_token_accounting(
    monkeypatch, settings, blocked
):
    from google import genai

    settings.AI_PROVIDER_KEYS = {"gemini": "test-only-key"}
    original = genai.Client
    requests = []
    body = stream_bytes(
        [
            {
                "candidates": [
                    {
                        "content": {"role": "model", "parts": [{"text": "Hello"}]},
                        "finishReason": "STOP",
                    }
                ],
                "usageMetadata": {
                    "promptTokenCount": 2,
                    "candidatesTokenCount": 3,
                    "thoughtsTokenCount": 4,
                    "totalTokenCount": 9,
                },
            }
        ]
    )
    if blocked:
        body = stream_bytes([{"promptFeedback": {"blockReason": "SAFETY"}}])

    def handler(request):
        requests.append(json.loads(request.content))
        return httpx2.Response(
            200, headers={"content-type": "text/event-stream"}, content=body
        )

    def client(**kwargs):
        kwargs["http_options"].httpx_async_client = httpx2.AsyncClient(
            transport=httpx2.MockTransport(handler)
        )
        return original(**kwargs)

    monkeypatch.setattr(genai, "Client", client)
    if blocked:
        with pytest.raises(ProviderError) as error:
            collect(GeminiAdapter(config("gemini")))
        assert error.value.code == "content_blocked" and not error.value.fallback
        return
    output = collect(GeminiAdapter(config("gemini")))
    assert output[0].text == "Hello"
    assert output[-1].input_tokens == 2 and output[-1].output_tokens == 7
    assert requests[0]["contents"][0]["role"] == "user"


def test_provider_errors_are_redacted_and_credentials_required(settings):
    settings.AI_PROVIDER_KEYS = {}
    with pytest.raises(ProviderError, match="provider_not_configured"):
        OpenAIAdapter(config("openai"))
    error = normalize_error(
        type("UpstreamError", (Exception,), {"status_code": 429})(
            "secret-key-and-prompt"
        )
    )
    assert error.retryable and str(error) == "provider_busy"
