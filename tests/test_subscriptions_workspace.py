import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest
from django.db import close_old_connections
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied
from rest_framework.test import APIClient

from subscriptions.models import CreditTransaction, Plan, Subscription
from subscriptions.services import activate, consume, quota_summary, refund


@pytest.fixture
def plan(db):
    return Plan.objects.create(
        name="Configured plan",
        code="configured",
        duration_days=30,
        price=0,
        currency="INR",
        entitlements={"ai_chat": 1, "assessment": 2},
    )


@pytest.mark.django_db
def test_credit_idempotency_refund_and_quota(academy_users, plan, settings):
    settings.SUBSCRIPTIONS_ENFORCED = True
    user = academy_users["student"]
    with pytest.raises(PermissionDenied):
        consume(user, "ai_chat", uuid.uuid4())
    activate(academy_users["admin"], user, plan)
    key = uuid.uuid4()
    debit = consume(user, "ai_chat", key)
    assert consume(user, "ai_chat", key).pk == debit.pk
    with pytest.raises(PermissionDenied):
        consume(user, "ai_chat", uuid.uuid4())
    refund(user, "ai_chat", key)
    refund(user, "ai_chat", key)
    assert CreditTransaction.objects.count() == 2
    assert quota_summary(user)["remaining"]["ai_chat"] == 1


@pytest.mark.django_db
def test_expired_plan_blocks_usage_but_preserves_workspace(
    academy_users, plan, settings
):
    settings.SUBSCRIPTIONS_ENFORCED = True
    user = academy_users["student"]
    sub = activate(academy_users["admin"], user, plan)
    from workspace.models import StudyItem

    StudyItem.objects.create(owner=user, kind="note", title="Saved", body="Preserve")
    Subscription.objects.filter(pk=sub.pk).update(
        starts_at=timezone.now() - timedelta(days=31),
        ends_at=timezone.now() - timedelta(days=1),
    )
    with pytest.raises(PermissionDenied):
        consume(user, "assessment", uuid.uuid4())
    assert StudyItem.objects.filter(owner=user).count() == 1


@pytest.mark.django_db(transaction=True)
def test_concurrent_credit_consumption(academy_users, plan, settings):
    settings.SUBSCRIPTIONS_ENFORCED = True
    user = academy_users["student"]
    activate(academy_users["admin"], user, plan)

    def work(_):
        close_old_connections()
        try:
            consume(user, "ai_chat", uuid.uuid4())
            return "ok"
        except PermissionDenied:
            return "denied"
        finally:
            close_old_connections()

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(work, range(2))) == ["denied", "ok"]


@pytest.mark.django_db
def test_workspace_ownership_and_validation(phase2):
    from ai_tutor.models import Conversation, Message

    users = phase2
    conversation = Conversation.objects.create(owner=users["author"], title="Private")
    message = Message.objects.create(
        conversation=conversation,
        role="assistant",
        position=1,
        status="completed",
        body="Private answer",
    )
    client = APIClient()
    client.force_authenticate(users["student"])
    assert (
        client.post(
            "/api/v1/workspace/items",
            {"kind": "answer", "answer": str(message.pk), "title": "bad"},
            format="json",
        ).status_code
        == 400
    )
    created = client.post(
        "/api/v1/workspace/items",
        {"kind": "note", "title": "Mine", "body": "study"},
        format="json",
    )
    assert created.status_code == 201
    pk = created.data["id"]
    client.force_authenticate(users["author"])
    assert client.get(f"/api/v1/workspace/items/{pk}").status_code == 404
    assert client.get("/api/v1/admin/audit-logs").status_code == 403


@pytest.mark.django_db
def test_paid_plan_pending_and_reconciliation_idempotent(academy_users, settings):
    p = Plan.objects.create(
        name="Paid",
        code="paid",
        duration_days=30,
        price="123.45",
        currency="INR",
        entitlements={"ai_chat": 10},
    )
    users = academy_users
    sub = activate(users["admin"], users["student"], p)
    assert sub.status == "pending"
    client = APIClient()
    client.force_authenticate(users["admin"])
    data = {
        "external_reference": "manual-reviewed-1",
        "amount": "123.45",
        "currency": "INR",
    }
    url = f"/api/v1/admin/subscriptions/{sub.pk}/reconcile_payment"
    first = client.post(url, data, format="json")
    second = client.post(url, data, format="json")
    assert first.status_code == 200 and second.status_code == 200
    assert first.data["id"] == second.data["id"]
    assert (
        Subscription.objects.filter(user=users["student"], status="active").count() == 1
    )


@pytest.mark.django_db
def test_self_subscription_does_not_reset_existing_quota(academy_users, plan):
    from subscriptions.services import request_subscription

    user = academy_users["student"]
    sub = request_subscription(user, plan)
    consume(user, "ai_chat", uuid.uuid4())
    assert request_subscription(user, plan).pk == sub.pk
    assert quota_summary(user)["remaining"]["ai_chat"] == 0
    assert Subscription.objects.filter(user=user, status="active").count() == 1


@pytest.mark.django_db
def test_unpriced_plan_needs_explicit_promotional_grant(academy_users, plan):
    from rest_framework.exceptions import ValidationError

    plan.price = None
    plan.save()
    with pytest.raises(ValidationError):
        activate(academy_users["admin"], academy_users["student"], plan)
    sub = activate(
        academy_users["admin"], academy_users["student"], plan, promotional=True
    )
    assert sub.status == "active" and sub.promotional
