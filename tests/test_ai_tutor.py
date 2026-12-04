from datetime import timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from asgiref.sync import async_to_sync
from django.utils import timezone

from ai_providers.adapters import Event, ProviderError
from ai_providers.models import ModelConfig, TaskRoute
from ai_tutor.models import AnswerFeedback, ChatRun, Conversation, MessageSource
from ai_tutor.services import answer_chat, prepare_chat, recover_expired
from knowledge.models import ContentVersion, LearningContent, Subject, Topic
from subscriptions.models import Plan
from subscriptions.services import activate
from usage.models import UsageAttempt, UsageWindow

from .conftest import authenticated

pytestmark = pytest.mark.django_db


def chat_data(**overrides):
    return {
        "request_id": str(uuid4()),
        "message": "Explain embeddings with an example.",
        **overrides,
    }


def test_chat_history_profiles_usage_and_replay(phase2):
    student = phase2["student"]
    student.profile.preferred_language = "hi"
    student.profile.ai_experience = "intermediate"
    student.profile.save()
    client = authenticated(student)
    data = chat_data()
    response = client.post("/api/v1/ai/chat", data, format="json")
    assert response.status_code == 200, response.data
    assert response.data["state"] == "completed"
    assert (
        response.data["language"] == "hi" and response.data["level"] == "intermediate"
    )
    assert len(phase2["calls"]) == 1
    usage = UsageAttempt.objects.get()
    assert usage.input_tokens == 10 and usage.output_tokens == 20
    assert usage.estimated_cost == Decimal("0.000075")
    assert client.post("/api/v1/ai/chat", data, format="json").status_code == 200
    assert UsageAttempt.objects.count() == 1 and Conversation.objects.count() == 1
    conflict = client.post(
        "/api/v1/ai/chat", {**data, "message": "Different question"}, format="json"
    )
    assert conflict.status_code == 409
    second = client.post(
        "/api/v1/ai/chat",
        chat_data(conversation_id=response.data["conversation"]),
        format="json",
    )
    assert second.status_code == 200, second.data
    assert len(phase2["calls"][-1][2]) == 3
    window = UsageWindow.objects.get()
    assert window.reserved_requests == window.successful_requests == 2
    usage_response = client.get("/api/v1/usage")
    assert (
        usage_response.status_code == 200 and usage_response.data["requests_used"] == 2
    )
    assert client.get("/api/v1/usage/attempts").data["count"] == 2
    assert client.get("/api/v1/admin/ai-usage").status_code == 403
    admin_usage = authenticated(phase2["admin"]).get("/api/v1/admin/ai-usage")
    assert admin_usage.status_code == 200
    assert str(admin_usage.data["results"][0]["user"]) == str(student.pk)


def test_all_conversation_resources_are_owner_scoped(phase2):
    client = authenticated(phase2["student"])
    response = client.post("/api/v1/ai/chat", chat_data(), format="json")
    conversation = response.data["conversation"]
    outsider = authenticated(phase2["author"])
    assert outsider.get(f"/api/v1/conversations/{conversation}").status_code == 404
    assert (
        outsider.get(f"/api/v1/conversations/{conversation}/messages").status_code
        == 404
    )
    assert outsider.delete(f"/api/v1/conversations/{conversation}").status_code == 404
    assert (
        outsider.get(f"/api/v1/ai/requests/{response.data['request_id']}").status_code
        == 404
    )
    assert (
        outsider.post(
            "/api/v1/ai/chat", chat_data(conversation_id=conversation), format="json"
        ).status_code
        == 404
    )
    assert (
        client.patch(
            f"/api/v1/conversations/{conversation}",
            {"title": "Revision", "saved": True},
            format="json",
        ).status_code
        == 200
    )
    assert (
        client.get(f"/api/v1/conversations/{conversation}/messages").data["count"] == 2
    )
    assert client.delete(f"/api/v1/conversations/{conversation}").status_code == 204
    assert ChatRun.objects.count() == 0
    assert (
        UsageAttempt.objects.count() == 1
    )  # Cost accounting survives history deletion.
    assert (
        client.post(
            "/api/v1/ai/chat",
            {
                "request_id": response.data["request_id"],
                "message": "Explain embeddings with an example.",
            },
            format="json",
        ).status_code
        == 409
    )


def test_knowledge_citations_and_unreviewed_content(phase2):
    client = authenticated(phase2["student"])
    response = client.post(
        "/api/v1/ai/chat",
        chat_data(mode="knowledge", topic_id=str(phase2["topic"].pk)),
        format="json",
    )
    assert response.status_code == 200, response.data
    assert response.data["message"]["answer_kind"] == "source_grounded"
    assert response.data["message"]["sources"][0]["label"] == "S1"
    assert MessageSource.objects.get().content_version_id == phase2["version"].pk
    phase2["content"].is_active = False
    phase2["content"].save()
    assert (
        client.post(
            "/api/v1/ai/chat",
            chat_data(mode="knowledge", topic_id=str(phase2["topic"].pk)),
            format="json",
        ).status_code
        == 400
    )


def test_chat_is_bound_to_selected_domain_and_conversation(phase2):
    student = phase2["student"]
    client = authenticated(student)
    subject = phase2["subject"]
    topic = phase2["topic"]
    response = client.post(
        "/api/v1/ai/chat",
        chat_data(
            mode="knowledge",
            subject_id=str(subject.pk),
            topic_id=str(topic.pk),
        ),
        format="json",
    )
    assert response.status_code == 200, response.data
    conversation = Conversation.objects.get(pk=response.data["conversation"])
    assert conversation.subject_id == subject.pk
    assert f"Selected domain={subject.name}" in phase2["calls"][-1][1]

    other = Subject.objects.create(name="Mathematics", slug="mathematics")
    mismatch = client.post(
        "/api/v1/ai/chat",
        chat_data(
            mode="knowledge",
            subject_id=str(other.pk),
            topic_id=str(topic.pk),
        ),
        format="json",
    )
    assert mismatch.status_code == 400
    switched = client.post(
        "/api/v1/ai/chat",
        chat_data(
            subject_id=str(other.pk),
            conversation_id=str(conversation.pk),
        ),
        format="json",
    )
    assert switched.status_code == 400


def test_chat_requires_domain_when_subscriptions_are_enforced(phase2, settings):
    settings.SUBSCRIPTIONS_ENFORCED = True
    student = phase2["student"]
    client = authenticated(student)
    response = client.post(
        "/api/v1/ai/chat", chat_data(), format="json"
    )
    assert response.status_code == 400
    assert "subject_id" in response.data

    subject = phase2["subject"]
    plan = Plan.objects.create(
        subject=subject,
        name="AI chat plan",
        code="ai-chat-plan",
        duration_days=30,
        price=0,
        currency="INR",
        entitlements={"ai_chat": 2},
    )
    activate(phase2["admin"], student, plan)
    allowed = client.post(
        "/api/v1/ai/chat",
        chat_data(subject_id=str(subject.pk)),
        format="json",
    )
    assert allowed.status_code == 200, allowed.data

    other = Subject.objects.create(name="Mathematics", slug="math-chat")
    topic = Topic.objects.create(subject=other, name="Algebra", slug="algebra")
    content = LearningContent.objects.create(topic=topic)
    version = ContentVersion.objects.create(
        content=content,
        number=1,
        title="Algebra",
        explanation="Algebra studies symbols and the rules for manipulating them.",
        author=phase2["author"],
        reviewer=phase2["reviewer"],
        status="published",
        published_at=timezone.now(),
        sources=[
            {
                "title": "Academy algebra lesson",
                "url": "https://academy.example/algebra",
                "license": "Academy original",
                "attribution": "Swarn Bharat",
            }
        ],
    )
    content.active_version = version
    content.save()
    denied = client.post(
        "/api/v1/ai/chat",
        chat_data(subject_id=str(other.pk)),
        format="json",
    )
    assert denied.status_code == 403


def test_missing_evidence_returns_safe_localized_answer(phase2):
    phase2["scripts"][phase2["model"].model_id] = [
        Event("delta", "[[NO_EVIDENCE]]"),
        Event("done", input_tokens=1, output_tokens=1),
    ]
    response = authenticated(phase2["student"]).post(
        "/api/v1/ai/chat",
        chat_data(
            mode="knowledge", topic_id=str(phase2["topic"].pk), language="hinglish"
        ),
        format="json",
    )
    assert response.status_code == 200, response.data
    assert response.data["message"]["answer_kind"] == "no_evidence"
    assert "enough evidence nahi hai" in response.data["message"]["body"]
    assert not response.data["message"]["sources"]


@pytest.mark.parametrize(
    "answer", ["No citation included.", "Fabricated source [S999]."]
)
def test_invalid_citations_fail_without_verified_sources(phase2, answer):
    phase2["scripts"][phase2["model"].model_id] = [
        Event("delta", answer),
        Event("done", input_tokens=1, output_tokens=2),
    ]
    response = authenticated(phase2["student"]).post(
        "/api/v1/ai/chat",
        chat_data(mode="knowledge", topic_id=str(phase2["topic"].pk)),
        format="json",
    )
    assert response.status_code == 503
    assert ChatRun.objects.get().error_code == "invalid_or_missing_citations"
    assert MessageSource.objects.count() == 0
    assert (
        UsageAttempt.objects.get().status == "completed"
    )  # Provider work is still billable.


def test_fallback_retries_log_every_attempt(phase2):
    model = phase2["model"]
    model.max_retries = 1
    model.save()
    phase2["scripts"][model.model_id] = [ProviderError("provider_busy", retryable=True)]
    fallback = ModelConfig.objects.create(
        provider=phase2["provider"], name="Fallback", model_id="fallback-model"
    )
    TaskRoute.objects.create(task="tutor", model=fallback, priority=2)
    response = authenticated(phase2["student"]).post(
        "/api/v1/ai/chat", chat_data(), format="json"
    )
    assert response.status_code == 200, response.data
    assert UsageAttempt.objects.count() == 3
    assert UsageAttempt.objects.filter(status="failed").count() == 2
    assert UsageAttempt.objects.get(status="completed").estimated_cost is None
    assert UsageWindow.objects.get().reserved_requests == 1


def test_routing_skips_models_that_cannot_fit_context(phase2):
    model = phase2["model"]
    model.max_context_chars = 1000
    model.save()
    fallback = ModelConfig.objects.create(
        provider=phase2["provider"],
        name="Larger context",
        model_id="large-context-model",
        max_context_chars=32000,
    )
    TaskRoute.objects.create(task="tutor", model=fallback, priority=2)
    response = authenticated(phase2["student"]).post(
        "/api/v1/ai/chat", chat_data(message="Explain AI. " * 150), format="json"
    )
    assert response.status_code == 200, response.data
    assert len(phase2["calls"]) == 1
    assert phase2["calls"][0][0] == fallback.model_id
    assert UsageAttempt.objects.filter(model=model, error_code="context_limit").exists()


def test_partial_stream_failure_never_falls_back(phase2):
    phase2["scripts"][phase2["model"].model_id] = [
        Event("delta", "Partial answer"),
        ProviderError("provider_timeout", retryable=True),
    ]
    fallback = ModelConfig.objects.create(
        provider=phase2["provider"], name="Fallback", model_id="fallback-model"
    )
    TaskRoute.objects.create(task="tutor", model=fallback, priority=2)
    response = authenticated(phase2["student"]).post(
        "/api/v1/ai/chat", chat_data(), format="json"
    )
    assert response.status_code == 503
    run = ChatRun.objects.get()
    assert run.state == "failed" and run.assistant_message.body == "Partial answer"
    assert UsageAttempt.objects.get().status == "partial"
    assert UsageWindow.objects.get().failed_requests == 1


def test_truncated_provider_output_retains_reported_cost(phase2):
    measured = Event("done", input_tokens=5, output_tokens=8)
    phase2["scripts"][phase2["model"].model_id] = [
        Event("delta", "Truncated answer"),
        ProviderError("provider_incomplete", fallback=False, usage=measured),
    ]
    response = authenticated(phase2["student"]).post(
        "/api/v1/ai/chat", chat_data(), format="json"
    )
    assert response.status_code == 503
    attempt = UsageAttempt.objects.get()
    assert attempt.status == "partial" and attempt.output_tokens == 8
    assert attempt.estimated_cost is not None


def test_safety_refusal_does_not_try_another_provider(phase2):
    phase2["scripts"][phase2["model"].model_id] = [
        ProviderError("content_blocked", fallback=False)
    ]
    response = authenticated(phase2["student"]).post(
        "/api/v1/ai/chat", chat_data(), format="json"
    )
    assert response.status_code == 503
    assert UsageAttempt.objects.count() == 1
    assert ChatRun.objects.get().error_code == "content_blocked"


def test_daily_safety_limit_is_not_a_billing_refund(phase2, settings):
    settings.AI_DAILY_REQUEST_LIMIT = 1
    client = authenticated(phase2["student"])
    assert client.post("/api/v1/ai/chat", chat_data(), format="json").status_code == 200
    assert client.post("/api/v1/ai/chat", chat_data(), format="json").status_code == 429
    assert Conversation.objects.count() == ChatRun.objects.count() == 1


def test_unconfigured_models_or_prompt_fail_before_reserving(phase2):
    TaskRoute.objects.all().update(is_active=False)
    response = authenticated(phase2["student"]).post(
        "/api/v1/ai/chat", chat_data(), format="json"
    )
    assert response.status_code == 503
    assert UsageWindow.objects.count() == ChatRun.objects.count() == 0


def test_feedback_is_owned_upsert_and_reviewable(phase2):
    client = authenticated(phase2["student"])
    answer = client.post("/api/v1/ai/chat", chat_data(), format="json").data["message"][
        "id"
    ]
    data = {
        "message": answer,
        "rating": "unhelpful",
        "reported": True,
        "comment": "The example is incorrect.",
    }
    assert (
        authenticated(phase2["author"])
        .post("/api/v1/feedback", data, format="json")
        .status_code
        == 400
    )
    first = client.post("/api/v1/feedback", data, format="json")
    assert first.status_code == 201, first.data
    assert client.post("/api/v1/feedback", data, format="json").status_code == 201
    assert AnswerFeedback.objects.count() == 1
    reviewer = authenticated(phase2["reviewer"])
    assert (
        reviewer.post(
            f"/api/v1/admin/answer-feedback/{first.data['id']}/review",
            {"review_state": "resolved", "resolution": "Reviewed and corrected."},
            format="json",
        ).status_code
        == 200
    )


def test_sse_events_are_actual_incremental_deltas(phase2):
    response = authenticated(phase2["student"]).post(
        "/api/v1/ai/chat",
        chat_data(stream=True),
        format="json",
        HTTP_ACCEPT="text/event-stream",
    )
    assert response.status_code == 200 and response.streaming
    assert response["Content-Type"] == "text/event-stream"

    async def consume():
        chunks = []
        async for chunk in response.streaming_content:
            chunks.append(chunk)
        return b"".join(chunks).decode()

    text = async_to_sync(consume)()
    assert "event: meta" in text and "event: delta" in text and "event: done" in text
    assert ChatRun.objects.get().state == "completed"


def test_stream_disconnect_preserves_partial_state_and_quota(phase2):
    data = {
        "request_id": uuid4(),
        "message": "Explain AI",
        "mode": "tutor",
        "stream": True,
    }
    prepared = prepare_chat(phase2["student"], data)

    async def disconnect():
        generator = answer_chat(prepared)
        event = await anext(generator)
        assert event["event"] == "delta"
        await generator.aclose()

    async_to_sync(disconnect)()
    run = ChatRun.objects.get()
    assert run.state == "cancelled"
    assert run.assistant_message.body
    assert UsageWindow.objects.get().failed_requests == 1
    assert UsageAttempt.objects.get().status == "cancelled"


def test_recover_expired_request_and_same_conversation_busy(phase2):
    data = {
        "request_id": uuid4(),
        "message": "Explain AI",
        "mode": "tutor",
        "stream": True,
    }
    prepared = prepare_chat(phase2["student"], data)
    client = authenticated(phase2["student"])
    assert (
        client.post(
            "/api/v1/ai/chat",
            chat_data(conversation_id=str(prepared.run.conversation_id)),
            format="json",
        ).status_code
        == 409
    )
    assert (
        client.delete(
            f"/api/v1/conversations/{prepared.run.conversation_id}"
        ).status_code
        == 409
    )
    ChatRun.objects.filter(pk=prepared.run.pk).update(
        deadline=timezone.now() - timedelta(seconds=1)
    )
    assert recover_expired(phase2["student"]) == 1
    assert recover_expired(phase2["student"]) == 0
    assert UsageWindow.objects.get().failed_requests == 1


def test_provider_configuration_is_admin_only_and_secrets_are_absent(phase2):
    reviewer = authenticated(phase2["reviewer"])
    assert reviewer.get("/api/v1/admin/ai-providers").status_code == 403
    admin = authenticated(phase2["admin"])
    response = admin.get("/api/v1/admin/ai-providers")
    assert response.status_code == 200
    assert "unit-test-only" not in str(response.data)
    assert response.data["results"][0]["credential_configured"] is True
    assert (
        admin.patch(
            f"/api/v1/admin/ai-models/{phase2['model'].pk}",
            {"parameters": {"api_key": "leak"}},
            format="json",
        ).status_code
        == 400
    )
