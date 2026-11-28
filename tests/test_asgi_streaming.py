import asyncio
import json
from contextlib import suppress
from uuid import uuid4

import pytest
from asgiref.sync import async_to_sync
from django.test import AsyncClient

from accounts.serializers import LoginSerializer
from ai_tutor.models import ChatRun

pytestmark = pytest.mark.django_db(transaction=True)


def test_authenticated_asgi_streaming_request(phase2):
    token = str(LoginSerializer.get_token(phase2["student"]).access_token)
    request_id = str(uuid4())

    async def request():
        client = AsyncClient()
        response = await client.post(
            "/api/v1/ai/chat",
            json.dumps(
                {
                    "request_id": request_id,
                    "message": "Explain AI.",
                    "stream": True,
                }
            ),
            content_type="application/json",
            headers={"authorization": f"Bearer {token}", "accept": "text/event-stream"},
        )
        assert response.status_code == 200
        assert response.is_async
        chunks = [chunk async for chunk in response.streaming_content]
        return b"".join(chunks).decode()

    body = async_to_sync(request)()
    assert (
        body.index("event: meta")
        < body.index("event: delta")
        < body.index("event: done")
    )
    assert ChatRun.objects.get(idempotency_key=request_id).state == "completed"


def test_asgi_disconnect_cancels_pending_generation(phase2, monkeypatch):
    from ai_providers.adapters import Event
    from usage.models import UsageAttempt, UsageWindow

    class SlowAdapter:
        async def stream(self, system, messages):
            yield Event("delta", "Provisional answer")
            await asyncio.sleep(60)
            yield Event("done", input_tokens=2, output_tokens=2)

    monkeypatch.setattr(
        "ai_providers.services.get_adapter", lambda model: SlowAdapter()
    )
    token = str(LoginSerializer.get_token(phase2["student"]).access_token)

    async def disconnect():
        response = await AsyncClient().post(
            "/api/v1/ai/chat",
            json.dumps(
                {
                    "request_id": str(uuid4()),
                    "message": "Explain AI.",
                    "stream": True,
                }
            ),
            content_type="application/json",
            headers={"authorization": f"Bearer {token}"},
        )
        assert response.status_code == 200
        iterator = response.streaming_content
        assert b"event: meta" in await anext(iterator)
        assert b"event: delta" in await anext(iterator)
        pending = asyncio.create_task(anext(iterator))
        await asyncio.sleep(0.05)
        pending.cancel()
        with suppress(asyncio.CancelledError):
            await pending
        await iterator.aclose()

    async_to_sync(disconnect)()
    assert ChatRun.objects.get().state == "cancelled"
    assert UsageWindow.objects.get().failed_requests == 1
    assert UsageAttempt.objects.get().status == "cancelled"
