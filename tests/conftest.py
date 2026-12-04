import pytest
from django.contrib.auth.models import Group
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import User
from ai_providers.adapters import Event
from ai_providers.models import ModelConfig, Provider, TaskRoute
from knowledge.models import ContentVersion, LearningContent, Subject, Topic
from prompts.models import PromptTemplate, PromptVersion


@pytest.fixture
def academy_users():
    users = {}
    for role in ("student", "author", "reviewer", "admin"):
        user = User.objects.create_user(
            f"{role}@phase2.example", "Phase2-strong-password!", full_name=role.title()
        )
        if role in ("author", "reviewer"):
            group, _ = Group.objects.get_or_create(name="content_reviewer")
            user.groups.add(group)
        elif role == "admin":
            group, _ = Group.objects.get_or_create(name="admin")
            user.groups.add(group)
        users[role] = user
    return users


@pytest.fixture
def phase2(academy_users, settings, monkeypatch):
    settings.AI_RETRY_BACKOFF_SECONDS = 0
    settings.AI_PROVIDER_KEYS = {
        "openai": "unit-test-only",
        "gemini": "unit-test-only",
        "anthropic": "unit-test-only",
    }
    from django.core.cache import cache

    cache.clear()
    provider = Provider.objects.create(code="openai")
    model = ModelConfig.objects.create(
        provider=provider,
        name="Test model",
        model_id="test-configured-model",
        input_cost_per_million="1.5",
        output_cost_per_million="3",
        currency="USD",
    )
    for task in ("tutor", "knowledge", "document"):
        template = PromptTemplate.objects.create(task=task, name=task)
        version = PromptVersion.objects.create(
            template=template,
            number=1,
            status="published",
            author=academy_users["author"],
            reviewer=academy_users["reviewer"],
            instructions="Teach at $level in $language. Reference data: $context",
            variables=["level", "language", "context"],
            tested_at=timezone.now(),
            published_at=timezone.now(),
        )
        version.tested_fingerprint = version.fingerprint()
        version.save()
        template.active_version = version
        template.save()
        TaskRoute.objects.create(task=task, model=model, priority=1)
    subject = Subject.objects.create(name="AI", slug="ai")
    topic = Topic.objects.create(subject=subject, name="Embeddings", slug="embeddings")
    content = LearningContent.objects.create(topic=topic)
    content_version = ContentVersion.objects.create(
        content=content,
        number=1,
        title="What are embeddings?",
        explanation="Embeddings represent inputs as numerical vectors.",
        author=academy_users["author"],
        reviewer=academy_users["reviewer"],
        status="published",
        published_at=timezone.now(),
        sources=[
            {
                "title": "Academy original lesson",
                "url": "https://academy.example/embeddings",
                "license": "Academy original",
                "attribution": "Swarn Bharat",
            }
        ],
    )
    content.active_version = content_version
    content.save()
    calls = []
    scripts = {}

    class FakeAdapter:
        def __init__(self, config):
            self.model = config

        async def stream(self, system, messages):
            calls.append((self.model.model_id, system, messages))
            script = scripts.get(
                self.model.model_id,
                [
                    Event(
                        "delta",
                        "AI explanation with examples. [S1]"
                        if '"label": "S1"' in system
                        else "AI explanation with examples.",
                    ),
                    Event("done", input_tokens=10, output_tokens=20),
                ],
            )
            if callable(script):
                script = script()
            for event in script:
                if isinstance(event, Exception):
                    raise event
                yield event

        async def available(self):
            return True

    monkeypatch.setattr("ai_providers.services.get_adapter", FakeAdapter)
    return {
        **academy_users,
        "model": model,
        "provider": provider,
        "topic": topic,
        "subject": subject,
        "content": content,
        "version": content_version,
        "calls": calls,
        "scripts": scripts,
    }


def authenticated(user):
    client = APIClient()
    client.force_authenticate(user)
    return client
