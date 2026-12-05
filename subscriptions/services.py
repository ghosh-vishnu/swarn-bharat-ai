from datetime import timedelta

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Sum
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied, ValidationError

from .models import CreditTransaction, Subscription

FEATURES = {"skill_assessment", "communication_assess", "ai_chat", "document_process", "document_qa", "quiz_generate", "assessment", "profile_analysis", "dashboard_personalize", 'voice_transcribe', 'voice_speech', 'notes_generate', 'assignment_assist', 'project_assist', 'project_generate', 'coding_run', 'coding_submit'}


def validate_entitlements(value):
    if not isinstance(value, dict) or set(value) - FEATURES:
        raise ValidationError("Unknown entitlement feature.")
    for limit in value.values():
        if limit is not None and (type(limit) is not int or limit < 0):
            raise ValidationError(
                "Limits must be nonnegative integers or null for unlimited."
            )
    return value


def current(user, subject=None):
    from .payments import advance_paid_periods
    advance_paid_periods(user)
    now = timezone.now()
    subscriptions = Subscription.objects.filter(
        user=user,
        status="active",
        starts_at__lte=now,
        ends_at__gt=now,
        subject__is_active=True,
    )
    if subject is not None:
        subscriptions = subscriptions.filter(subject_id=getattr(subject, "pk", subject))
    return subscriptions.select_related("plan", "subject").first()


@transaction.atomic
def consume(user, feature, request_id, units=1, subject=None):
    user = get_user_model().objects.select_for_update().get(pk=user.pk)
    subject_id = getattr(subject, "pk", subject)
    if not user.is_active or user.status != "active":
        raise PermissionDenied("Account is not active.")
    from .payments import advance_paid_periods
    advance_paid_periods(user)
    previous = CreditTransaction.objects.filter(
        user=user, feature=feature, request_id=request_id, kind="consume"
    ).first()
    if previous:
        if subject_id is not None and previous.subject_id != subject_id:
            raise ValidationError("Request key was already used for another domain.")
        if (
            previous.units != units
            or CreditTransaction.objects.filter(
                user=user, feature=feature, request_id=request_id, kind="refund"
            ).exists()
        ):
            raise ValidationError(
                "Request key already consumed or refunded; use a new request key."
            )
        return previous
    if feature not in FEATURES or type(units) is not int or units <= 0:
        raise ValidationError("Invalid credit operation.")
    if subject_id is None:
        active = Subscription.objects.filter(
            user=user,
            status="active",
            starts_at__lte=timezone.now(),
            ends_at__gt=timezone.now(),
            subject__is_active=True,
        ).select_related("plan", "subject")
        if active.count() > 1:
            raise ValidationError("Select a domain before using this feature.")
        sub = active.first()
    else:
        sub = current(user, subject_id)
    from .wallet import debit_wallet, trial_access
    if sub is None and settings.SUBSCRIPTIONS_ENFORCED and not trial_access(user, feature):
        raise PermissionDenied("An active subscription is required.")
    if sub:
        if feature not in sub.entitlements:
            raise PermissionDenied("Feature not included in subscription.")
        limit = sub.entitlements[feature]
        used = (
            CreditTransaction.objects.filter(
                subscription=sub, feature=feature
            ).aggregate(total=Sum("units"))["total"]
            or 0
        )
        if limit is not None and used + units > limit:
            raise PermissionDenied("Subscription quota exhausted.")
    debit = CreditTransaction.objects.create(
        user=user,
        subscription=sub,
        subject_id=sub.subject_id if sub else subject_id,
        feature=feature,
        request_id=request_id,
        units=units,
        kind="consume",
    )
    if settings.CREDIT_WALLET_ENFORCED:
        debit_wallet(user, debit)
    return debit


@transaction.atomic
def refund(user, feature, request_id):
    get_user_model().objects.select_for_update().get(pk=user.pk)
    debit = CreditTransaction.objects.filter(
        user=user, feature=feature, request_id=request_id, kind="consume"
    ).first()
    if debit:
        row, created = CreditTransaction.objects.get_or_create(
            user=user,
            feature=feature,
            request_id=request_id,
            kind="refund",
            defaults={
                "subscription": debit.subscription,
                "subject_id": debit.subject_id,
                "units": -debit.units,
            },
        )
        if created:
            from .wallet import refund_wallet
            refund_wallet(user, debit)
        return row


@transaction.atomic
def activate(actor, user, plan, promotional=False):
    get_user_model().objects.select_for_update().get(pk=user.pk)
    if not plan.is_active:
        raise ValidationError("Plan is inactive.")
    if not plan.subject_id or not plan.subject.is_active:
        raise ValidationError("Assign this plan to an active domain before granting it.")
    validate_entitlements(plan.entitlements)
    if plan.price is None and not promotional:
        raise ValidationError(
            "Plan pricing is not configured. Explicit promotional access requires an administrator."
        )
    pending = bool(plan.price and not promotional)
    now = timezone.now()
    Subscription.objects.filter(
        user=user,
        subject_id=plan.subject_id,
        status="active",
        ends_at__lte=now,
    ).update(status="expired")
    if not pending:
        Subscription.objects.filter(
            user=user, subject_id=plan.subject_id, status="active"
        ).update(status="cancelled")
    sub = Subscription.objects.create(
        user=user,
        plan=plan,
        subject_id=plan.subject_id,
        status="pending" if pending else "active",
        starts_at=now,
        ends_at=now + timedelta(days=plan.duration_days),
        entitlements=plan.entitlements.copy(),
        promotional=promotional,
    )
    from reporting.services import audit

    audit(
        actor,
        "subscription.activate",
        sub,
        {"user_id": str(user.pk), "promotional": promotional},
    )
    return sub


def quota_summary(user, subject=None):
    if subject is None:
        active = Subscription.objects.filter(
            user=user,
            status="active",
            starts_at__lte=timezone.now(),
            ends_at__gt=timezone.now(),
            subject__is_active=True,
        ).select_related("plan", "subject")
        if active.count() > 1:
            return {
                "subscription_id": None,
                "subject_id": None,
                "enforced": settings.SUBSCRIPTIONS_ENFORCED,
                "status": "select_domain",
                "ends_at": None,
                "remaining": {},
                "domains": list(
                    active.values("subject_id", "subject__name").distinct()
                ),
            }
        sub = active.first()
    else:
        sub = current(user, subject)
    used = (
        dict(
            CreditTransaction.objects.filter(subscription=sub, user=user)
            .values("feature")
            .annotate(total=Sum("units"))
            .values_list("feature", "total")
        )
        if sub
        else {}
    )
    return {
        "subscription_id": str(sub.pk) if sub else None,
        "subject_id": str(sub.subject_id) if sub and sub.subject_id else None,
        "enforced": settings.SUBSCRIPTIONS_ENFORCED,
        "status": sub.status if sub else "none",
        "ends_at": sub.ends_at if sub else None,
        "remaining": {
            key: None if limit is None else max(0, limit - used.get(key, 0))
            for key, limit in (sub.entitlements.items() if sub else [])
        },
    }


@transaction.atomic
def request_subscription(user, plan):
    get_user_model().objects.select_for_update().get(pk=user.pk)
    if not plan.subject_id or not plan.subject.is_active:
        raise ValidationError("Select a plan assigned to an active domain.")
    active = current(user, plan.subject_id)
    if active:
        if active.plan_id == plan.pk:
            return active
        raise ValidationError(
            "An active plan already exists. Plan changes require administrator reconciliation."
        )
    pending = Subscription.objects.filter(
        user=user, plan=plan, status="pending"
    ).first()
    if pending:
        return pending
    return activate(user, user, plan)


@transaction.atomic
def reconcile_payment(actor, subscription_id, data):
    """Reconcile manually verified funds; a public client cannot assert payment success."""
    from django.shortcuts import get_object_or_404

    from reporting.services import audit

    from .models import Payment

    original = get_object_or_404(Subscription, pk=subscription_id)
    get_user_model().objects.select_for_update().get(pk=original.user_id)
    sub = (
        Subscription.objects.select_for_update(of=('self',))
        .select_related("plan", "subject")
        .get(pk=original.pk)
    )
    if not sub.subject_id or not sub.plan.subject_id:
        raise ValidationError("Assign this subscription to a domain before reconciling payment.")
    old = Payment.objects.filter(external_reference=data["external_reference"]).first()
    if old:
        if (
            old.subscription_id != sub.pk
            or old.amount != data["amount"]
            or old.currency != data["currency"]
        ):
            raise ValidationError("Payment reference already used with other details.")
        return old.renewed_subscription or sub
    Subscription.objects.filter(
        user_id=sub.user_id,
        subject_id=sub.subject_id,
        status="active",
        ends_at__lte=timezone.now(),
    ).update(status="expired")
    if (
        not sub.plan.is_active
        or sub.plan.price is None
        or sub.plan.price != data["amount"]
        or sub.plan.currency != data["currency"]
    ):
        raise ValidationError("Payment does not match configured plan price/currency.")
    if (
        Subscription.objects.filter(user_id=sub.user_id, status="active")
        .filter(subject_id=sub.subject_id)
        .exclude(pk=sub.pk)
        .exists()
    ):
        raise ValidationError(
            "Another subscription is active; cancel it before replacing."
        )
    validate_entitlements(sub.plan.entitlements)
    now = timezone.now()
    if sub.status == "active" and sub.ends_at > now:
        raise ValidationError(
            "Renewal is available after the current period ends; this prevents resetting quotas early."
        )
    payment = Payment.objects.create(subscription=sub, status="paid", **data)
    # Each renewal is its own quota period; retaining old subscription preserves the ledger.
    old_end = sub.ends_at
    sub.status = "expired" if old_end <= now else "cancelled"
    sub.save()
    renewed = Subscription.objects.create(
        user_id=sub.user_id,
        plan=sub.plan,
        subject_id=sub.subject_id,
        status="active",
        starts_at=now,
        ends_at=now + timedelta(days=sub.plan.duration_days),
        entitlements=sub.plan.entitlements.copy(),
    )
    payment.renewed_subscription = renewed
    payment.save(update_fields=["renewed_subscription", "updated_at"])
    audit(
        actor,
        "subscription.payment_reconciled",
        renewed,
        {
            "previous_id": str(sub.pk),
            "payment_reference": data["external_reference"],
        },
    )
    return renewed
