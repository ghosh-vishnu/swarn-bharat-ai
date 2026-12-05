import base64
import hashlib
import hmac
import json
import uuid
from datetime import timedelta
from decimal import Decimal

import pytest
from django.contrib.auth.models import Group
from django.db.models import Sum
from django.utils import timezone

from accounts.models import User
from ai_providers.evaluations import execute_evaluation
from ai_providers.models import EvaluationRun
from operations.models import (
    DatabaseBackup,
    OperationalAlert,
    SecurityEvent,
    WorkerHeartbeat,
)
from reporting.communications import (
    publish_announcement,
    queue_notification_emails,
    send_email_delivery,
)
from reporting.models import EmailDelivery, Notification, NotificationPreference
from subscriptions.models import (
    CreditGrant,
    CreditPack,
    CreditPricing,
    Invoice,
    Payment,
    Plan,
    PurchaseOrder,
    Subscription,
    WalletEntry,
)
from subscriptions.payments import apply_verified_payment
from subscriptions.services import consume, refund
from subscriptions.wallet import claim_trial, grant_credits, wallet_summary
from tests.test_universities_portfolio import api, data, post
from tests.test_universities_portfolio import campus as _campus

campus = _campus

pytestmark = pytest.mark.django_db


@pytest.fixture
def bill(phase2, settings, monkeypatch):
    s = phase2
    s["student"].groups.add(Group.objects.get_or_create(name="student")[0])
    s["student"].email_verified = True
    s["student"].save()
    settings.CREDIT_WALLET_ENFORCED = True
    settings.SUBSCRIPTIONS_ENFORCED = False
    settings.RAZORPAY_KEY_ID = "test_checkout_key"
    settings.RAZORPAY_KEY_SECRET = "test_secret_only"
    settings.RAZORPAY_WEBHOOK_SECRET = "test_webhook_secret"
    settings.EMAIL_CALLBACK_SECRET = "test_email_callback_secret"
    pack = CreditPack.objects.create(
        code="credits-100",
        name="100 credit pack",
        credits=100,
        price="99.00",
        currency="INR",
    )
    created, payments = [], {}

    def fake_order(row):
        result = {
            "id": "order_" + row.pk.hex,
            "amount": int(row.amount * 100),
            "currency": row.currency,
            "receipt": row.pk.hex,
        }
        created.append(result)
        return result

    monkeypatch.setattr("subscriptions.gateway.create_order", fake_order)
    monkeypatch.setattr(
        "subscriptions.gateway.fetch_payment", lambda key: payments[key]
    )
    return {**s, "pack": pack, "gateway_orders": created, "gateway_payments": payments}


def purchase(bill, **kwargs):
    body = {"request_id": str(uuid.uuid4()), "pack_id": str(bill["pack"].pk)}
    body.update(kwargs)
    if "plan_id" in kwargs:
        body.pop("pack_id")
    return data(post(api(bill["student"]), "payments/orders", body), 201)


def captured(bill, order, refunded=0):
    entity = {
        "id": "pay_" + order["id"].replace("-", ""),
        "order_id": order["provider_order_id"],
        "amount": int(Decimal(order["amount"]) * 100),
        "currency": "INR",
        "status": "captured",
        "amount_refunded": refunded,
    }
    bill["gateway_payments"][entity["id"]] = entity
    return entity


def webhook(bill, entity, key=None, raw=None, signature=None):
    body = (
        raw
        or json.dumps(
            {
                "event": "payment.captured",
                "payload": {"payment": {"entity": {"id": entity["id"]}}},
            }
        ).encode()
    )
    signature = (
        signature or hmac.new(b"test_webhook_secret", body, hashlib.sha256).hexdigest()
    )
    return api().post(
        "/api/v1/payments/webhook",
        body,
        content_type="application/json",
        HTTP_X_RAZORPAY_SIGNATURE=signature,
        HTTP_X_RAZORPAY_EVENT_ID=key or str(uuid.uuid4()),
    )


def test_trial_once_email_verified_and_wallet_is_separate(bill, settings):
    row = data(post(api(bill["student"]), "trials"))
    assert data(post(api(bill["student"]), "trials"))["id"] == row["id"]
    assert wallet_summary(bill["student"])["balance"] == 50
    assert CreditGrant.objects.filter(kind="trial").count() == 1
    settings.SUBSCRIPTIONS_ENFORCED = True
    consume(bill["student"], "ai_chat", uuid.uuid4(), subject=bill["subject"])
    assert wallet_summary(bill["student"])["balance"] == 49
    assert not Subscription.objects.filter(user=bill["student"]).exists()


def test_trial_rejects_unverified_and_noneligible_accounts(bill):
    bill["student"].email_verified = False
    bill["student"].save()
    assert post(api(bill["student"]), "trials").status_code == 403
    assert post(api(bill["author"]), "trials").status_code == 403


def test_wallet_feature_rate_idempotent_consumption_and_failure_refund(bill):
    claim_trial(bill["student"])
    CreditPricing.objects.create(feature="ai_chat", units_per_operation=7)
    key = uuid.uuid4()
    first = consume(bill["student"], "ai_chat", key)
    assert consume(bill["student"], "ai_chat", key).pk == first.pk
    assert wallet_summary(bill["student"])["balance"] == 43
    refund(bill["student"], "ai_chat", key)
    refund(bill["student"], "ai_chat", key)
    assert wallet_summary(bill["student"])["balance"] == 50
    assert WalletEntry.objects.aggregate(total=Sum("units"))["total"] == 50


def test_trial_consumed_before_purchased_and_expiry_is_audited(bill):
    trial = claim_trial(bill["student"])
    grant_credits(bill["student"], 100, "topup", "test-topup")
    consume(bill["student"], "ai_chat", uuid.uuid4(), units=10)
    trial.grant.refresh_from_db()
    assert trial.grant.remaining == 40
    CreditGrant.objects.filter(pk=trial.grant_id).update(
        expires_at=timezone.now() - timedelta(seconds=1)
    )
    assert wallet_summary(bill["student"])["balance"] == 100
    assert WalletEntry.objects.filter(kind="expire", units=-40).count() == 1


def test_paid_pack_webhook_grants_once_and_invoice_is_private(bill):
    order = purchase(bill)
    entity = captured(bill, order)
    key = str(uuid.uuid4())
    data(webhook(bill, entity, key))
    data(webhook(bill, entity, key))
    data(webhook(bill, entity))
    assert wallet_summary(bill["student"])["balance"] == 100
    assert Payment.objects.count() == 1 and Invoice.objects.count() == 1
    invoice = Invoice.objects.get()
    assert (
        api(bill["author"]).get("/api/v1/invoices/" + str(invoice.pk)).status_code
        == 404
    )
    result = api(bill["student"]).get(
        "/api/v1/invoices/" + str(invoice.pk) + "/download"
    )
    assert result.status_code == 200 and b"".join(result.streaming_content).startswith(
        b"%PDF"
    )


def test_webhook_signature_amount_and_event_reuse_are_verified(bill):
    order = purchase(bill)
    entity = captured(bill, order)
    assert webhook(bill, entity, signature="f" * 64).status_code == 403
    entity["amount"] += 1
    assert webhook(bill, entity).status_code == 400
    assert not Payment.objects.exists()
    entity["amount"] -= 1
    key = str(uuid.uuid4())
    data(webhook(bill, entity, key))
    raw = json.dumps(
        {
            "event": "order.paid",
            "payload": {"payment": {"entity": {"id": entity["id"]}}},
        }
    ).encode()
    assert webhook(bill, entity, key, raw).status_code == 409


def test_order_creation_idempotency_missing_gateway_and_uncertain_order(
    bill, settings, monkeypatch
):
    key = str(uuid.uuid4())
    first = purchase(bill, request_id=key)
    assert purchase(bill, request_id=key)["id"] == first["id"]
    assert len(bill["gateway_orders"]) == 1
    from subscriptions.gateway import GatewayUnavailable

    monkeypatch.setattr(
        "subscriptions.gateway.create_order",
        lambda row: (_ for _ in ()).throw(GatewayUnavailable()),
    )
    assert (
        post(
            api(bill["student"]),
            "payments/orders",
            {"request_id": str(uuid.uuid4()), "pack_id": str(bill["pack"].pk)},
        ).status_code
        == 503
    )
    assert PurchaseOrder.objects.filter(state="uncertain").count() == 1
    assert (
        post(
            api(bill["student"]),
            "payments/orders",
            {"request_id": str(uuid.uuid4()), "pack_id": str(bill["pack"].pk)},
        ).status_code
        == 409
    )
    settings.RAZORPAY_KEY_SECRET = ""
    assert (
        post(
            api(bill["student"]),
            "payments/orders",
            {"request_id": str(uuid.uuid4()), "pack_id": str(bill["pack"].pk)},
        ).status_code
        == 503
    )


def test_checkout_client_signature_cannot_assert_uncaptured_payment(bill):
    order = purchase(bill)
    entity = captured(bill, order)
    signature = hmac.new(
        b"test_secret_only",
        (order["provider_order_id"] + "|" + entity["id"]).encode(),
        hashlib.sha256,
    ).hexdigest()
    entity["status"] = "authorized"
    body = {
        "razorpay_order_id": order["provider_order_id"],
        "razorpay_payment_id": entity["id"],
        "razorpay_signature": signature,
    }
    assert post(api(bill["student"]), "payments/verify", body).status_code == 400
    entity["status"] = "captured"
    assert data(post(api(bill["student"]), "payments/verify", body))["state"] == "paid"


def test_full_refund_revokes_unspent_credits_and_tracks_spent_debt(bill):
    order = purchase(bill)
    entity = captured(bill, order)
    apply_verified_payment(entity)
    consume(bill["student"], "ai_chat", uuid.uuid4(), units=30)
    entity["amount_refunded"] = entity["amount"]
    apply_verified_payment(entity)
    apply_verified_payment(entity)
    assert wallet_summary(bill["student"])["balance"] == -30
    grant_credits(bill["student"], 50, "topup", "repayment-topup")
    assert wallet_summary(bill["student"])["balance"] == 20
    assert Payment.objects.get().status == "refunded"


def test_expired_unspent_pack_does_not_create_refund_debt(bill):
    order = purchase(bill)
    entity = captured(bill, order)
    apply_verified_payment(entity)
    CreditGrant.objects.filter(kind="topup").update(
        expires_at=timezone.now() - timedelta(seconds=1)
    )
    assert wallet_summary(bill["student"])["balance"] == 0
    entity["amount_refunded"] = entity["amount"]
    apply_verified_payment(entity)
    assert wallet_summary(bill["student"])["balance"] == 0


def test_subscription_payment_snapshot_and_scheduled_renewal(bill):
    plan = Plan.objects.create(
        subject=bill["subject"],
        name="Student monthly",
        code="monthly",
        price=99,
        currency="INR",
        duration_days=30,
        billing_cycle="monthly",
        included_credits=100,
        entitlements={"ai_chat": 100},
    )
    first = purchase(bill, plan_id=str(plan.pk))
    plan.price = 199
    plan.save()
    apply_verified_payment(captured(bill, first))
    first_sub = Subscription.objects.get(paid_order_id=first["id"])
    assert first_sub.status == "active"
    second = purchase(bill, plan_id=str(plan.pk))
    apply_verified_payment(captured(bill, second))
    second_sub = Subscription.objects.get(paid_order_id=second["id"])
    assert second_sub.status == "pending" and second_sub.starts_at == first_sub.ends_at
    assert wallet_summary(bill["student"])["available_credits"] == 100
    assert wallet_summary(bill["student"])["scheduled_credits"] == 100


def test_topup_does_not_grant_feature_entitlement_without_subscription(bill, settings):
    settings.SUBSCRIPTIONS_ENFORCED = True
    grant_credits(bill["student"], 100, "topup", "credits-only")
    with pytest.raises(Exception) as caught:
        consume(bill["student"], "ai_chat", uuid.uuid4())
    assert caught.value.status_code == 403
    assert wallet_summary(bill["student"])["balance"] == 100


def test_admin_user_creation_roles_self_escalation_and_session_revocation(bill):
    admin = api(bill["admin"])
    body = {
        "email": "managed@example.com",
        "full_name": "Managed student",
        "password": "New-strong-password-2026!",
        "roles": ["student"],
    }
    row = data(post(admin, "admin/users", body), 201)
    assert "password" not in row and row["roles"] == ["student"]
    assert (
        post(
            admin,
            "admin/users",
            {**body, "email": "admin-created@example.com", "roles": ["admin"]},
        ).status_code
        == 403
    )
    path = "/api/v1/admin/users/" + row["id"] + "/roles"
    before = User.objects.get(pk=row["id"]).token_version
    row = data(
        admin.patch(
            path,
            {
                "expected_updated_at": row["updated_at"],
                "roles": ["content_reviewer"],
                "reason": "Assigned editorial duties.",
            },
            format="json",
        )
    )
    assert row["roles"] == ["content_reviewer"]
    assert User.objects.get(pk=row["id"]).token_version == before + 1
    assert (
        admin.patch(
            "/api/v1/admin/users/" + str(bill["admin"].pk) + "/roles",
            {
                "expected_updated_at": bill["admin"].updated_at.isoformat(),
                "roles": ["admin"],
                "reason": "Self-change",
            },
            format="json",
        ).status_code
        == 403
    )
    assert api(bill["student"]).get("/api/v1/admin/users").status_code == 403


def test_superuser_role_grants_and_settings_revision(bill):
    root = User.objects.create_superuser(
        "root@example.com", "Strong-root-password-2026!", full_name="Root"
    )
    client = api(root)
    target = data(
        api(bill["admin"]).get("/api/v1/admin/users/" + str(bill["student"].pk))
    )
    result = data(
        client.patch(
            "/api/v1/admin/users/" + target["id"] + "/roles",
            {
                "expected_updated_at": target["updated_at"],
                "roles": ["admin"],
                "reason": "Approved administrator appointment.",
            },
            format="json",
        )
    )
    assert result["is_staff"] and not result["is_superuser"]
    settings = data(client.get("/api/v1/admin/settings"))
    assert (
        data(
            client.patch(
                "/api/v1/admin/settings",
                {"revision": settings["revision"], "trial_enabled": False},
                format="json",
            )
        )["revision"]
        == 2
    )
    assert (
        client.patch(
            "/api/v1/admin/settings",
            {"revision": 1, "trial_enabled": True},
            format="json",
        ).status_code
        == 409
    )


def test_notification_preferences_independent_channels_and_signed_delivery_callback(
    bill,
):
    student = api(bill["student"])
    prefs = data(student.get("/api/v1/notification-preferences"))
    data(
        student.patch(
            "/api/v1/notification-preferences",
            {
                "revision": prefs["revision"],
                "email_reminders": True,
                "in_app_subscription": False,
            },
            format="json",
        )
    )
    notification = Notification.objects.create(
        owner=bill["student"],
        kind="subscription",
        title="Plan renewal",
        body="Renew when ready.",
        deduplication_key="test-renewal",
    )
    queue_notification_emails()
    delivery = EmailDelivery.objects.get(notification=notification)
    send_email_delivery(delivery.pk)
    delivery.refresh_from_db()
    assert delivery.state == "accepted"
    assert data(student.get("/api/v1/notifications"))["count"] == 0
    raw = json.dumps(
        {
            "event_id": str(uuid.uuid4()),
            "delivery_id": str(delivery.pk),
            "timestamp": int(timezone.now().timestamp()),
            "status": "delivered",
        }
    ).encode()
    signature = hmac.new(b"test_email_callback_secret", raw, hashlib.sha256).hexdigest()
    assert (
        api()
        .post(
            "/api/v1/email/delivery-callback",
            raw,
            content_type="application/json",
            HTTP_X_SWARN_SIGNATURE="f" * 64,
        )
        .status_code
        == 403
    )
    for _ in range(2):
        data(
            api().post(
                "/api/v1/email/delivery-callback",
                raw,
                content_type="application/json",
                HTTP_X_SWARN_SIGNATURE=signature,
            )
        )
    delivery.refresh_from_db()
    assert delivery.state == "delivered"


def test_announcement_publication_idempotency_revoke_and_email_opt_in(bill):
    body = {
        "request_id": str(uuid.uuid4()),
        "segment": "student",
        "title": "New course",
        "body": "The reviewed course is available.",
        "expires_at": (timezone.now() + timedelta(days=1)).isoformat(),
    }
    row = data(post(api(bill["admin"]), "admin/announcements", body), 201)
    assert (
        data(post(api(bill["admin"]), "admin/announcements", body))["id"] == row["id"]
    )
    publish_announcement(row["id"])
    publish_announcement(row["id"])
    assert (
        Notification.objects.filter(
            announcement_id=row["id"], owner=bill["student"]
        ).count()
        == 1
    )
    queue_notification_emails()
    assert not EmailDelivery.objects.exists()
    assert data(api(bill["student"]).get("/api/v1/notifications"))["count"] == 1
    data(post(api(bill["admin"]), "admin/announcements/" + row["id"] + "/revoke"))
    assert data(api(bill["student"]).get("/api/v1/notifications"))["count"] == 0


def test_security_monitoring_protected_health_metrics_and_backup_config(bill, settings):
    assert api(bill["student"]).get("/api/v1/admin/metrics").status_code == 403
    assert SecurityEvent.objects.filter(kind="access_denied").exists()
    result = data(api(bill["admin"]).get("/api/v1/admin/metrics?hours=1"))
    assert "security_events" in result
    assert api(bill["admin"]).get("/api/v1/admin/health").status_code == 503
    WorkerHeartbeat.objects.create(last_seen_at=timezone.now())
    assert data(api(bill["admin"]).get("/api/v1/admin/health"))["healthy"]
    settings.BACKUPS_ENABLED = False
    assert post(api(bill["admin"]), "admin/backups").status_code == 400
    assert not DatabaseBackup.objects.exists()


def test_unconfigured_alert_is_not_marked_sent(bill, settings):
    from operations.tasks import deliver_alert

    settings.OPS_WEBHOOK_URL = ""
    row = OperationalAlert.objects.create(
        key="missing-provider", kind="test", summary={"count": 1}
    )
    deliver_alert(row.pk)
    row.refresh_from_db()
    assert row.state == "pending" and row.error_code == "alert_integration_unconfigured"


def test_evaluation_cases_gateway_metering_independent_review_and_apply(bill):
    admin = api(bill["admin"])
    prompt = bill["model"].routes.get(task="tutor").task
    from prompts.models import PromptTemplate

    version = PromptTemplate.objects.get(task=prompt).active_version
    suite = data(
        post(
            admin,
            "admin/ai-evaluation-suites",
            {
                "name": "Tutor regression",
                "version": 1,
                "prompt_version": str(version.pk),
                "cases": [
                    {
                        "question": "Explain this concept",
                        "variables": {
                            "level": "beginner",
                            "language": "en",
                            "context": "",
                        },
                        "required_terms": ["explanation"],
                        "forbidden_terms": ["password"],
                    }
                ],
            },
        ),
        201,
    )
    body = {
        "request_id": str(uuid.uuid4()),
        "suite_id": suite["id"],
        "model_ids": [str(bill["model"].pk)],
    }
    run = data(post(admin, "admin/ai-evaluations", body), 201)
    execute_evaluation(run["id"])
    run = data(admin.get("/api/v1/admin/ai-evaluations/" + run["id"]))
    assert run["state"] == "completed" and run["results"][0]["passed"]
    assert run["comparison"]["models"][0]["total_provider_cost"] is not None
    review = {"decision": "approved", "reason": "Reviewed bounded regression evidence."}
    assert (
        post(admin, "admin/ai-evaluations/" + run["id"] + "/review", review).status_code
        == 403
    )
    other = User.objects.create_user(
        "review-admin@example.com", "Review-strong-password!", full_name="Reviewer"
    )
    other.groups.add(Group.objects.get(name="admin"))
    data(post(api(other), "admin/ai-evaluations/" + run["id"] + "/review", review))
    result = data(
        post(
            admin,
            "admin/ai-evaluations/" + run["id"] + "/apply",
            {
                "model_id": str(bill["model"].pk),
                "routing_fingerprint": run["comparison"]["routing_fingerprint"],
                "reason": "Approved primary route.",
            },
        )
    )
    assert result["primary_model_id"] == str(bill["model"].pk)


def test_evaluation_configuration_changes_invalidate_route_optimization(bill):
    from ai_providers.evaluations import EvaluationRunSerializer, model_snapshot
    from ai_providers.models import EvaluationSuite
    from coursework.services import fingerprint
    from prompts.models import PromptTemplate

    version = PromptTemplate.objects.get(task="tutor").active_version
    suite = EvaluationSuite.objects.create(
        author=bill["admin"],
        name="Regression",
        version=1,
        prompt_version=version,
        cases=[
            {
                "question": "Explain",
                "variables": {"level": "beginner", "language": "en", "context": ""},
                "required_terms": ["explanation"],
                "forbidden_terms": [],
            }
        ],
    )
    run = EvaluationRun.objects.create(
        actor=bill["admin"],
        suite=suite,
        request_id=uuid.uuid4(),
        payload_hash="a" * 64,
        snapshot={
            "prompt_fingerprint": version.fingerprint(),
            "models": {
                str(bill["model"].pk): {
                    "fingerprint": fingerprint(model_snapshot(bill["model"]))
                }
            },
        },
    )
    run.selected_models.add(bill["model"])
    execute_evaluation(run.pk)
    bill["model"].parameters = {"temperature": 0.1}
    bill["model"].save()
    run.refresh_from_db()
    assert not EvaluationRunSerializer(run).data["comparison"]["models"][0]["eligible"]


def test_backup_encryption_and_authenticated_archive_verification(
    bill, settings, monkeypatch, tmp_path
):
    import io

    from rest_framework.exceptions import ValidationError

    from operations.backups import MAGIC, backup_target, create_backup, verify_backup

    settings.BACKUPS_ENABLED = True
    settings.BACKUP_ENCRYPTION_KEY = base64.urlsafe_b64encode(b"t" * 32).decode()
    settings.BACKUP_ROOT = tmp_path
    monkeypatch.setattr("operations.backups.shutil.which", lambda value: value)
    archive = b"PGDMP-test-archive-data" * 100
    processes = []

    class Sink(io.BytesIO):
        def close(self):
            self.captured = self.getvalue()
            super().close()

    class Process:
        def __init__(self, command, **kwargs):
            self.command, self.options = command, kwargs
            self.stdout = io.BytesIO(archive)
            self.stdin = Sink()
            processes.append(self)

        def poll(self):
            return 0

        def wait(self, timeout=None):
            return 0

        def kill(self):
            pass

    monkeypatch.setattr("operations.backups.subprocess.Popen", Process)
    row = DatabaseBackup.objects.create(requested_by=bill["admin"])
    create_backup(row.pk)
    row.refresh_from_db()
    assert row.status == "completed"
    path = backup_target(row.storage_name)
    encrypted = path.read_bytes()
    assert encrypted.startswith(MAGIC) and archive not in encrypted
    assert "PGPASSWORD" in processes[0].options["env"]
    assert not any("password" in argument.lower() for argument in processes[0].command)
    verify_backup(row)
    row.refresh_from_db()
    assert row.verified_at is not None and processes[1].stdin.captured == archive
    path.write_bytes(encrypted[:-1] + bytes([encrypted[-1] ^ 1]))
    with pytest.raises(ValidationError):
        verify_backup(row)
    with pytest.raises(ValidationError):
        backup_target("../outside.enc")


def test_smtp_backoff_and_bounced_address_suppression(bill, monkeypatch):
    NotificationPreference.objects.create(owner=bill["student"], email_reminders=True)
    first = Notification.objects.create(
        owner=bill["student"],
        kind="system",
        title="Reminder",
        body="Test",
        deduplication_key="smtp-retry",
    )
    delivery = EmailDelivery.objects.create(notification=first)
    calls = []

    def fail_send(*args, **kwargs):
        calls.append(1)
        raise OSError("SMTP test failure")

    monkeypatch.setattr("reporting.communications.EmailMessage.send", fail_send)
    send_email_delivery(delivery.pk)
    send_email_delivery(delivery.pk)
    delivery.refresh_from_db()
    assert len(calls) == 1 and delivery.state == "failed" and delivery.attempts == 1
    delivery.state = "bounced"
    delivery.save()
    second = Notification.objects.create(
        owner=bill["student"],
        kind="system",
        title="Second reminder",
        body="Test",
        deduplication_key="smtp-suppressed",
    )
    next_delivery = EmailDelivery.objects.create(notification=second)
    send_email_delivery(next_delivery.pk)
    next_delivery.refresh_from_db()
    assert next_delivery.state == "suppressed" and len(calls) == 1


def test_captured_payment_for_inactive_user_is_held_then_reconciled(bill):
    order = purchase(bill)
    entity = captured(bill, order)
    bill["student"].status = "suspended"
    bill["student"].save()
    result = apply_verified_payment(entity)
    assert result.state == "review_required" and Invoice.objects.count() == 1
    assert not CreditGrant.objects.exists()
    bill["student"].status, bill["student"].is_active = "active", True
    bill["student"].save()
    result = data(
        post(
            api(bill["admin"]),
            "admin/payment-orders/" + order["id"] + "/fulfill",
            {"reason": "Account conflict resolved; verified capture reviewed."},
        )
    )
    assert (
        result["state"] == "paid" and wallet_summary(bill["student"])["balance"] == 100
    )
    assert (
        post(
            api(bill["admin"]),
            "admin/payment-orders/" + order["id"] + "/fulfill",
            {"reason": "Duplicate"},
        ).status_code
        == 409
    )


def test_role_change_invalidates_preexisting_jwt(bill):
    from rest_framework.test import APIClient

    client = APIClient()
    login = data(
        post(
            client,
            "auth/login",
            {"email": bill["student"].email, "password": "Phase2-strong-password!"},
        )
    )
    client.credentials(HTTP_AUTHORIZATION="Bearer " + login["access"])
    assert client.get("/api/v1/me").status_code == 200
    target = data(
        api(bill["admin"]).get("/api/v1/admin/users/" + str(bill["student"].pk))
    )
    data(
        api(bill["admin"]).patch(
            "/api/v1/admin/users/" + target["id"] + "/roles",
            {
                "expected_updated_at": target["updated_at"],
                "roles": ["content_reviewer"],
                "reason": "New editorial assignment",
            },
            format="json",
        )
    )
    assert client.get("/api/v1/me").status_code == 401


def test_paid_future_period_activates_without_resetting_previous_quota(bill):
    from subscriptions.payments import advance_paid_periods

    plan = Plan.objects.create(
        subject=bill["subject"],
        name="Period plan",
        code="period-plan",
        price=99,
        currency="INR",
        duration_days=30,
        included_credits=100,
        entitlements={"ai_chat": 20},
    )
    first, second = (
        purchase(bill, plan_id=str(plan.pk)),
        purchase(bill, plan_id=str(plan.pk)),
    )
    apply_verified_payment(captured(bill, first))
    apply_verified_payment(captured(bill, second))
    now = timezone.now()
    Subscription.objects.filter(paid_order_id=first["id"]).update(
        starts_at=now - timedelta(days=30), ends_at=now - timedelta(seconds=1)
    )
    Subscription.objects.filter(paid_order_id=second["id"]).update(
        starts_at=now - timedelta(seconds=1), ends_at=now + timedelta(days=30)
    )
    advance_paid_periods(bill["student"])
    assert Subscription.objects.get(paid_order_id=first["id"]).status == "expired"
    assert Subscription.objects.get(paid_order_id=second["id"]).status == "active"


def test_institution_announcement_respects_membership_revocation(campus):
    from universities.models import InstitutionMembership

    row = data(
        post(
            api(campus["admin"]),
            "admin/announcements",
            {
                "request_id": str(uuid.uuid4()),
                "institution_id": campus["institution"]["id"],
                "segment": "student",
                "title": "Campus update",
                "body": "Private campus bulletin.",
                "expires_at": (timezone.now() + timedelta(days=1)).isoformat(),
            },
        ),
        201,
    )
    publish_announcement(row["id"])
    assert data(api(campus["student"]).get("/api/v1/notifications"))["count"] == 1
    assert data(api(campus["admin"]).get("/api/v1/notifications"))["count"] == 0
    InstitutionMembership.objects.filter(pk=campus["student_membership"]["id"]).update(
        status="revoked"
    )
    assert data(api(campus["student"]).get("/api/v1/notifications"))["count"] == 0


@pytest.mark.django_db(transaction=True)
def test_concurrent_wallet_consumption_cannot_overspend(bill):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from django.db import close_old_connections
    from rest_framework.exceptions import PermissionDenied

    grant_credits(bill["student"], 1, "promotion", "single-credit")
    barrier = Barrier(2)

    def spend(index):
        close_old_connections()
        try:
            barrier.wait(timeout=10)
            try:
                consume(bill["student"], "ai_chat", uuid.uuid4())
                return 200
            except PermissionDenied:
                return 403
        finally:
            close_old_connections()

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(spend, range(2))) == [200, 403]
    assert wallet_summary(bill["student"])["balance"] == 0
