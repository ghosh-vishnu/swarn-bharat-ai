from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from django.db import connections
from rest_framework.exceptions import APIException

from common.review import new_revision
from knowledge.models import ContentVersion
from knowledge.services import save_taxonomy
from usage.services import reserve

pytestmark = pytest.mark.django_db(transaction=True)


def parallel(operations):
    barrier = Barrier(len(operations))

    def invoke(operation):
        try:
            barrier.wait(timeout=10)
            return operation()
        except APIException:
            return "rejected"
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=len(operations)) as pool:
        futures = [pool.submit(invoke, operation) for operation in operations]
        return [future.result(timeout=30) for future in futures]


def test_concurrent_daily_reservations_do_not_exceed_limit(phase2, settings):
    settings.AI_DAILY_REQUEST_LIMIT = 1
    results = parallel([lambda: str(reserve(phase2["student"]))] * 2)
    assert results.count("rejected") == 1


def test_concurrent_version_numbers_are_unique_and_ordered(phase2):
    def create():
        return new_revision(
            phase2["content"],
            ContentVersion,
            "content",
            phase2["author"],
            {
                "title": "Draft",
                "explanation": "Original lesson",
                "sources": phase2["version"].sources,
            },
        ).number

    assert sorted(parallel([create, create])) == [2, 3]


def test_concurrent_prerequisite_changes_cannot_create_cycle(phase2):
    from knowledge.models import Topic

    first = phase2["topic"]
    second = Topic.objects.create(subject=first.subject, name="Second", slug="second")

    def change(source, dependency):
        save_taxonomy(Topic, {"prerequisites": [dependency]}, source)
        return "ok"

    results = parallel([lambda: change(first, second), lambda: change(second, first)])
    assert sorted(results) == ["ok", "rejected"]


def test_concurrent_identical_chat_is_reserved_only_once(phase2):
    from uuid import uuid4

    from ai_tutor.models import ChatRun
    from ai_tutor.services import prepare_chat
    from usage.models import UsageWindow

    data = {
        "request_id": uuid4(),
        "message": "Explain AI.",
        "mode": "tutor",
        "stream": False,
    }

    def prepare():
        prepare_chat(phase2["student"], data)
        return "prepared"

    assert sorted(parallel([prepare, prepare])) == ["prepared", "rejected"]
    assert ChatRun.objects.count() == 1
    assert UsageWindow.objects.get().reserved_requests == 1
