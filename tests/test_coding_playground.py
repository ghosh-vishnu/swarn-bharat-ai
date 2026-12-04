import base64
import uuid
from datetime import timedelta

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from coding import runner
from coding.models import CodingQuestion, Execution
from coding.services import process
from subscriptions.models import CreditTransaction

pytestmark = pytest.mark.django_db


def client(user):
    api = APIClient()
    api.force_authenticate(user)
    return api


@pytest.fixture
def sandbox(academy_users, settings, monkeypatch):
    settings.SUBSCRIPTIONS_ENFORCED = False
    settings.CODING_SANDBOX_URL = "https://sandbox.example.test"
    settings.CODING_SANDBOX_ISOLATION_CONFIRMED = True
    settings.CODING_LANGUAGE_IDS = ["71"]
    monkeypatch.setattr("coding.services.enqueue", lambda pk: None)
    calls = []

    def transport(method, path, **kwargs):
        calls.append((method, path, kwargs))
        if path == "/config_info":
            return {"enable_network": False, "allow_enable_network": False}
        if path == "/languages":
            return [{"id": 71, "name": "Python fixture"}]
        if method == "POST":
            return {"token": str(uuid.uuid4())}
        return {
            "status": {"id": 3, "description": "Accepted"},
            "stdout": base64.b64encode(b"42\n").decode(),
            "stderr": None,
            "compile_output": None,
            "time": "0.01",
            "memory": 1200,
        }

    from django.core.cache import cache

    cache.clear()
    monkeypatch.setattr("coding.runner.request", transport)
    return academy_users | {"calls": calls, "transport": transport}


def execute(setup, **changes):
    body = {
        "request_id": str(uuid.uuid4()),
        "language_id": 71,
        "source_code": "print(42)",
        "stdin": "",
        **changes,
    }
    response = client(setup["student"]).post(
        "/api/v1/coding/executions", body, format="json"
    )
    assert response.status_code == 202, response.json()
    return response.json()["data"], body


def test_missing_sandbox_is_explicit_and_no_local_fallback(academy_users, settings):
    settings.CODING_SANDBOX_ISOLATION_CONFIRMED = False
    api = client(academy_users["student"])
    assert api.get("/api/v1/coding/runtimes").json()["data"]["available"] is False
    response = api.post(
        "/api/v1/coding/executions",
        {
            "request_id": str(uuid.uuid4()),
            "language_id": 71,
            "source_code": "print(42)",
        },
        format="json",
    )
    assert response.status_code == 503 and Execution.objects.count() == 0


def test_execution_limits_idempotence_ownership_and_bounded_output(sandbox):
    setup = sandbox
    row, body = execute(
        setup,
        enable_network=True,
        callback_url="http://127.0.0.1/private",
        cpu_time_limit=9999,
    )
    process(row["id"])
    api = client(setup["student"])
    value = api.get("/api/v1/coding/executions/" + row["id"]).json()["data"]
    assert value["state"] == "completed" and value["result"]["stdout"] == "42\n"
    assert (
        api.post("/api/v1/coding/executions", body, format="json").json()["data"]["id"]
        == row["id"]
    )
    assert (
        api.post(
            "/api/v1/coding/executions",
            {**body, "source_code": "print(43)"},
            format="json",
        ).status_code
        == 409
    )
    assert (
        client(setup["author"])
        .get("/api/v1/coding/executions/" + row["id"])
        .status_code
        == 404
    )
    payload = next(call[2]["payload"] for call in setup["calls"] if call[0] == "POST")
    assert (
        payload["enable_network"] is False
        and payload["cpu_time_limit"] == 2
        and payload["memory_limit"] == 131072
    )
    assert (
        "callback_url" not in payload
        and "additional_files" not in payload
        and "command_line_arguments" not in payload
    )
    assert len([call for call in setup["calls"] if call[0] == "POST"]) == 1


def test_transport_rejects_redirects_and_oversized_responses(
    academy_users, settings, monkeypatch
):
    settings.CODING_SANDBOX_URL = "https://sandbox.example.test"
    settings.CODING_SANDBOX_ISOLATION_CONFIRMED = True
    settings.CODING_LANGUAGE_IDS = ["71"]
    calls, closed = [], []

    class Response:
        status_code = 200

        def iter_content(self, size):
            yield b"x" * 1_000_001

        def close(self):
            closed.append(True)

    def request(method, url, **kwargs):
        calls.append((url, kwargs))
        return Response()

    monkeypatch.setattr("coding.runner.requests.request", request)
    with pytest.raises(runner.SandboxUnavailable):
        runner.request("GET", "/config_info")
    assert calls[0][0] == "https://sandbox.example.test/config_info"
    assert (
        calls[0][1]["allow_redirects"] is False
        and calls[0][1]["stream"] is True
        and closed
    )
    with pytest.raises(runner.SandboxUnavailable):
        runner.request("GET", "/config_info", base_url="https://different.example.test")
    assert len(calls) == 1


def test_runner_truncates_output_and_never_trusts_internal_errors(
    sandbox, settings, monkeypatch
):
    from types import SimpleNamespace

    settings.CODING_OUTPUT_MAX_BYTES = 8
    monkeypatch.setattr(
        "coding.runner.request",
        lambda *args, **kwargs: {
            "status": {"id": 3, "description": "Accepted"},
            "stdout": base64.b64encode(b"0123456789").decode(),
        },
    )
    result = runner.poll(
        SimpleNamespace(provider_url=settings.CODING_SANDBOX_URL), str(uuid.uuid4())
    )
    assert result["stdout"] == "01234567" and result["output_truncated"]
    monkeypatch.setattr(
        "coding.runner.request",
        lambda *args, **kwargs: {"status": {"id": 13}, "stdout": "private-host-error"},
    )
    with pytest.raises(runner.SandboxUnavailable):
        runner.poll(
            SimpleNamespace(provider_url=settings.CODING_SANDBOX_URL), str(uuid.uuid4())
        )


def test_hidden_case_input_and_outputs_never_leak(sandbox):
    setup = sandbox
    question = CodingQuestion.objects.create(
        author=setup["admin"],
        title="Answer",
        statement="Compute the answer",
        difficulty="beginner",
        samples=[{"stdin": "", "expected_output": "42"}],
        tests=[{"stdin": "SECRET_TEST_INPUT", "expected_output": "42\n"}],
        is_active=True,
    )
    api = client(setup["student"])
    public = api.get("/api/v1/coding/questions").json()["data"]["results"][0]
    assert "tests" not in public
    body = {
        "request_id": str(uuid.uuid4()),
        "language_id": 71,
        "source_code": "print(42)",
        "question_id": str(question.pk),
    }
    response = api.post("/api/v1/coding/submissions", body, format="json")
    assert response.status_code == 202
    pk = response.json()["data"]["id"]
    process(pk)
    result = api.get("/api/v1/coding/submissions/" + pk).json()["data"]
    assert result["result"]["accepted"] and result["result"]["score_percent"] == 100
    assert (
        "SECRET_TEST_INPUT" not in str(result)
        and "stdout" not in result["result"]
        and "cases" not in result
    )


def test_unknown_dispatch_outcome_is_not_automatically_resent(sandbox, monkeypatch):
    setup = sandbox
    row, _ = execute(setup)
    calls = []

    def timeout(*args, **kwargs):
        calls.append(1)
        raise runner.SandboxUnavailable()

    monkeypatch.setattr("coding.runner.create", timeout)
    process(row["id"])
    process(row["id"])
    current = Execution.objects.get(pk=row["id"])
    assert (
        current.state == "failed"
        and current.error_code == "dispatch_outcome_unknown"
        and len(calls) == 1
    )
    assert (
        CreditTransaction.objects.filter(
            user=setup["student"], feature="coding_run", kind="refund"
        ).count()
        == 1
    )


def test_poll_outage_recovers_known_token_without_duplicate_execution(
    sandbox, monkeypatch
):
    setup = sandbox
    row, _ = execute(setup)
    original = runner.poll
    monkeypatch.setattr(
        "coding.runner.poll",
        lambda *args: (_ for _ in ()).throw(runner.SandboxUnavailable()),
    )
    process(row["id"])
    current = Execution.objects.get(pk=row["id"])
    assert current.state == "running" and current.cases[0]["token"]
    monkeypatch.setattr("coding.runner.poll", original)
    process(row["id"])
    current.refresh_from_db()
    assert current.state == "completed" and not current.error_code
    assert len([call for call in setup["calls"] if call[0] == "POST"]) == 1


def test_lost_dispatch_lease_and_expiration_fail_closed(sandbox):
    setup = sandbox
    row, _ = execute(setup)
    Execution.objects.filter(pk=row["id"]).update(
        state="dispatching", lease_until=timezone.now() - timedelta(seconds=1)
    )
    process(row["id"])
    assert Execution.objects.get(pk=row["id"]).error_code == "dispatch_outcome_unknown"
    row, _ = execute(setup)
    Execution.objects.filter(pk=row["id"]).update(
        deadline=timezone.now() - timedelta(seconds=1)
    )
    process(row["id"])
    assert Execution.objects.get(pk=row["id"]).state == "failed"


def test_network_capability_must_be_disabled(sandbox, monkeypatch):
    from django.core.cache import cache

    cache.clear()
    monkeypatch.setattr(
        "coding.runner.request",
        lambda *args, **kwargs: {"enable_network": True, "allow_enable_network": True},
    )
    response = client(sandbox["student"]).get("/api/v1/coding/runtimes")
    assert response.json()["data"]["available"] is False


def test_invalid_runtime_size_and_admin_permissions(sandbox):
    api = client(sandbox["student"])
    body = {
        "request_id": str(uuid.uuid4()),
        "language_id": 999,
        "source_code": "print(42)",
    }
    assert api.post("/api/v1/coding/executions", body, format="json").status_code == 400
    assert (
        api.post(
            "/api/v1/coding/executions",
            {**body, "language_id": 71, "source_code": "x" * 64001},
            format="json",
        ).status_code
        == 400
    )
    assert api.get("/api/v1/admin/coding-questions").status_code == 403
