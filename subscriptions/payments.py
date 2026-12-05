import hashlib
import hmac
import json
from datetime import timedelta
from decimal import Decimal

from dateutil.relativedelta import relativedelta
from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.generics import get_object_or_404

from accounts.models import User
from ai_tutor.services import Conflict
from coursework.services import fingerprint
from operations.security import security_event
from reporting.services import audit

from . import gateway
from .models import (
    CreditGrant,
    CreditPack,
    Invoice,
    Payment,
    PaymentWebhook,
    Plan,
    PurchaseOrder,
    Subscription,
)
from .services import validate_entitlements
from .wallet import grant_credits, revoke_grant


def segment_eligible(user, segment):
    if segment == "student":
        return user.groups.filter(name="student").exists()
    from universities.access import active_memberships

    return active_memberships(user).filter(role="faculty").exists()


@transaction.atomic
def prepare_order(user, values):
    user = User.objects.select_for_update().get(pk=user.pk)
    if not user.is_active or user.status != "active" or not user.email_verified:
        raise PermissionDenied(
            "Checkout requires an active account with a verified email."
        )
    signature = fingerprint(values)
    old = PurchaseOrder.objects.filter(
        user=user, request_id=values["request_id"]
    ).first()
    if old:
        if old.payload_hash != signature:
            raise Conflict("Purchase key was used for another product.")
        if old.state in ["creating", "uncertain"]:
            raise Conflict(
                "Gateway order is pending reconciliation; do not create a duplicate purchase."
            )
        return old, False
    if PurchaseOrder.objects.filter(
        user=user, state__in=["creating", "uncertain"]
    ).exists():
        raise Conflict("Resolve the pending gateway purchase before creating another.")
    if values.get("plan_id"):
        product = get_object_or_404(
            Plan,
            pk=values["plan_id"],
            is_active=True,
            subject__is_active=True,
            price__gt=0,
        )
        if not segment_eligible(user, product.segment):
            raise PermissionDenied(
                "This plan is not available to your account segment."
            )
        validate_entitlements(product.entitlements)
        other = (
            Subscription.objects.filter(
                user=user,
                subject_id=product.subject_id,
                status__in=["active", "pending"],
                ends_at__gt=timezone.now(),
            )
            .exclude(plan=product)
            .filter(paid_order__isnull=False)
        )
        if (
            other.exists()
            or Subscription.objects.filter(
                user=user,
                subject_id=product.subject_id,
                status="active",
                ends_at__gt=timezone.now(),
            )
            .exclude(plan=product)
            .exists()
        ):
            raise Conflict(
                "Plan changes need administrator reconciliation before checkout."
            )
        snapshot = {
            "name": product.name,
            "credits": product.included_credits,
            "duration_days": product.duration_days,
            "billing_cycle": product.billing_cycle,
            "entitlements": product.entitlements,
            "subject_id": str(product.subject_id),
            "segment": product.segment,
        }
        fields = {"plan": product}
    else:
        product = get_object_or_404(CreditPack, pk=values["pack_id"], is_active=True)
        snapshot = {
            "name": product.name,
            "credits": product.credits,
            "validity_days": product.validity_days,
        }
        fields = {"pack": product}
    if product.currency != "INR" or product.price < Decimal("1.00"):
        raise ValidationError(
            "This gateway integration supports configured INR products of at least INR 1.00."
        )
    row = PurchaseOrder.objects.create(
        user=user,
        request_id=values["request_id"],
        payload_hash=signature,
        amount=product.price,
        currency=product.currency,
        snapshot=snapshot,
        **fields,
    )
    return row, True


def bind_order(row, response):
    if (
        not isinstance(response.get("id"), str)
        or not response["id"].startswith("order_")
        or response.get("amount") != int(row.amount * 100)
        or response.get("currency") != row.currency
        or response.get("receipt") != row.pk.hex
    ):
        raise gateway.GatewayUnavailable()
    row.provider_order_id = response["id"]
    row.state, row.error_code = "ready", ""
    row.save(update_fields=["provider_order_id", "state", "error_code", "updated_at"])


def checkout(user, values):
    # No transaction is held across the external network call.
    if not settings.RAZORPAY_KEY_ID or not settings.RAZORPAY_KEY_SECRET:
        raise gateway.GatewayUnavailable()
    row, create = prepare_order(user, values)
    if create:
        try:
            response = gateway.create_order(row)
            with transaction.atomic():
                User.objects.select_for_update().get(pk=user.pk)
                row.refresh_from_db()
                bind_order(row, response)
        except gateway.GatewayUnavailable:
            PurchaseOrder.objects.filter(pk=row.pk, state="creating").update(
                state="uncertain", error_code="gateway_reconciliation_required"
            )
            raise
    return row


@transaction.atomic
def advance_paid_periods(user):
    User.objects.select_for_update().get(pk=user.pk)
    now = timezone.now()
    Subscription.objects.filter(user=user, status="active", ends_at__lte=now).update(
        status="expired"
    )
    for sub in Subscription.objects.filter(
        user=user, paid_order__isnull=False, status="pending", starts_at__lte=now
    ).order_by("starts_at", "id"):
        if sub.ends_at <= now:
            sub.status = "expired"
        elif not Subscription.objects.filter(
            user=user, subject_id=sub.subject_id, status="active"
        ).exists():
            sub.status = "active"
        else:
            continue
        sub.save(update_fields=["status", "updated_at"])


def fulfill(order, payment):
    now = timezone.now()
    if not order.user.is_active or order.user.status != "active":
        order.state = "review_required"
        order.save(update_fields=["state", "updated_at"])
        return
    if order.plan_id:
        advance_paid_periods(order.user)
        future = Subscription.objects.filter(
            user=order.user,
            subject_id=order.snapshot["subject_id"],
            status__in=["active", "pending"],
            ends_at__gt=now,
        ).filter(Q(status="active") | Q(paid_order__isnull=False))
        if future.exclude(plan_id=order.plan_id).exists():
            order.state = "review_required"
            order.save(update_fields=["state", "updated_at"])
            return
        last = future.order_by("-ends_at").first()
        start = last.ends_at if last else now
        cycle = order.snapshot["billing_cycle"]
        end = start + (
            relativedelta(months=1)
            if cycle == "monthly"
            else relativedelta(years=1)
            if cycle == "annual"
            else timedelta(days=order.snapshot["duration_days"])
        )
        subscription = Subscription.objects.create(
            user=order.user,
            plan=order.plan,
            subject_id=order.snapshot["subject_id"],
            paid_order=order,
            status="pending" if start > now else "active",
            starts_at=start,
            ends_at=end,
            entitlements=order.snapshot["entitlements"],
        )
        payment.subscription = subscription
        payment.save(update_fields=["subscription", "updated_at"])
        if order.snapshot["credits"]:
            grant_credits(
                order.user,
                order.snapshot["credits"],
                "subscription",
                f"purchase:{order.pk}",
                end,
                start,
            )
    else:
        days = order.snapshot["validity_days"]
        grant_credits(
            order.user,
            order.snapshot["credits"],
            "topup",
            f"purchase:{order.pk}",
            now + timedelta(days=days) if days else None,
        )
    order.state = "paid"
    order.save(update_fields=["state", "updated_at"])


def validate_payment(entity, order):
    if (
        entity.get("order_id") != order.provider_order_id
        or entity.get("amount") != int(order.amount * 100)
        or entity.get("currency") != order.currency
        or entity.get("status") not in ["captured", "refunded"]
    ):
        raise ValidationError(
            "Payment does not match the server-created order or is not captured."
        )
    amount_refunded = entity.get("amount_refunded", 0)
    if type(amount_refunded) is not int or not 0 <= amount_refunded <= entity["amount"]:
        raise ValidationError("Invalid refunded amount.")


@transaction.atomic
def apply_verified_payment(
    entity, event_id=None, digest=None, event_type="manual_reconciliation"
):
    order = get_object_or_404(
        PurchaseOrder.objects.select_related("user", "plan", "pack"),
        provider_order_id=entity.get("order_id"),
    )
    User.objects.select_for_update().get(pk=order.user_id)
    order.refresh_from_db()
    validate_payment(entity, order)
    event = None
    if event_id:
        event, _ = PaymentWebhook.objects.get_or_create(
            event_id=event_id,
            defaults={"payload_hash": digest, "event_type": event_type},
        )
        if event.payload_hash != digest:
            raise Conflict("Webhook event ID was reused with another body.")
        if event.processed:
            return order
    payment = Payment.objects.filter(order=order).first()
    if payment and payment.external_reference != entity["id"]:
        order.state = "review_required"
        order.error_code = "duplicate_order_payment"
        order.save(update_fields=["state", "error_code", "updated_at"])
        security_event(
            "payment_reconciliation_required", metadata={"order_id": str(order.pk)}
        )
    elif payment is None:
        payment = Payment.objects.create(
            order=order,
            external_reference=entity["id"],
            amount=order.amount,
            currency=order.currency,
            status="paid",
        )
        fulfill(order, payment)
        Invoice.objects.create(
            payment=payment,
            user=order.user,
            number=f"SBA-{payment.pk.hex}",
            snapshot={
                "document_type": "payment_receipt",
                "merchant_name": settings.BILLING_MERCHANT_NAME,
                "customer_name": order.user.full_name,
                "customer_email": order.user.email,
                "description": order.snapshot["name"],
                "amount": str(order.amount),
                "currency": order.currency,
                "gateway_reference": payment.external_reference,
                "issued_at": timezone.now().isoformat(),
                "tax_note": "Payment receipt; no tax registration or tax amount is asserted by this document.",
            },
        )
    if payment and payment.external_reference == entity["id"]:
        refunded = Decimal(entity.get("amount_refunded", 0)) / 100
        if refunded > payment.refunded_amount:
            grant = CreditGrant.objects.filter(
                source_reference=f"purchase:{order.pk}"
            ).first()
            if grant:
                units = int(Decimal(grant.units) * refunded / order.amount)
                revoke_grant(grant, units)
            payment.refunded_amount = refunded
            if refunded == order.amount:
                payment.status = "refunded"
                order.state = "refunded"
                Subscription.objects.filter(paid_order=order).update(status="cancelled")
                order.save(update_fields=["state", "updated_at"])
            payment.save(update_fields=["status", "refunded_amount", "updated_at"])
    if event:
        event.processed = True
        event.save(update_fields=["processed", "updated_at"])
    audit(None, "payment.verified", order, {"event_type": event_type})
    return order


def process_webhook(raw, signature, event_id):
    if not settings.RAZORPAY_WEBHOOK_SECRET:
        raise gateway.GatewayUnavailable()
    expected = hmac.new(
        settings.RAZORPAY_WEBHOOK_SECRET.encode(), raw, hashlib.sha256
    ).hexdigest()
    if not hmac.compare_digest(expected, signature or ""):
        security_event("invalid_payment_signature")
        raise PermissionDenied("Invalid webhook signature.")
    if not event_id or len(event_id) > 200 or len(raw) > 262144:
        raise ValidationError("Invalid webhook identity or body size.")
    digest = hashlib.sha256(raw).hexdigest()
    previous = PaymentWebhook.objects.filter(event_id=event_id).first()
    if previous:
        if previous.payload_hash != digest:
            raise Conflict("Webhook event ID was reused with another body.")
        if previous.processed:
            return
    try:
        body = json.loads(raw)
        event_type = body["event"]
        if event_type not in [
            "payment.captured",
            "order.paid",
            "payment.refunded",
            "refund.processed",
        ]:
            return
        payload = body["payload"]
        if "payment" in payload:
            payment_id = payload["payment"]["entity"]["id"]
        else:
            payment_id = payload["refund"]["entity"]["payment_id"]
        if not isinstance(payment_id, str):
            raise TypeError()
    except (KeyError, TypeError, ValueError):
        raise ValidationError("Invalid webhook payload.") from None
    # The provider API is authoritative for current capture/refund state, including out-of-order events.
    entity = gateway.fetch_payment(payment_id)
    if entity.get("id") != payment_id:
        raise ValidationError("Payment identity mismatch.")
    return apply_verified_payment(entity, event_id, digest, event_type)
