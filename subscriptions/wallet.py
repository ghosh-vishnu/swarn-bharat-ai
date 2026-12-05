from datetime import timedelta

from django.db import transaction
from django.db.models import Case, IntegerField, Q, Sum, Value, When
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied, ValidationError

from accounts.models import User
from operations.policy import platform_policy
from reporting.services import audit

from .models import (
    CreditGrant,
    CreditPricing,
    CreditWallet,
    TrialAllocation,
    WalletEntry,
)


def locked_wallet(user):
    current = User.objects.select_for_update().get(pk=user.pk)
    if not current.is_active or current.status != "active":
        raise PermissionDenied("Account is inactive.")
    return CreditWallet.objects.get_or_create(user=current)[0]


def expire_grants(wallet):
    for grant in wallet.grants.filter(expires_at__lte=timezone.now(), remaining__gt=0):
        units, grant.remaining = grant.remaining, 0
        grant.save(update_fields=["remaining", "updated_at"])
        WalletEntry.objects.create(
            wallet=wallet, grant=grant, kind="expire", units=-units
        )


def recover_debt(wallet):
    for grant in available_grants(wallet).order_by("created_at", "id"):
        if not wallet.debt:
            break
        units = min(wallet.debt, grant.remaining)
        wallet.debt -= units
        grant.remaining -= units
        grant.save(update_fields=["remaining", "updated_at"])
        audit(None, "wallet.debt_recovered", grant, {"units": units})
    wallet.save(update_fields=["debt", "updated_at"])


@transaction.atomic
def grant_credits(
    user,
    units,
    kind,
    reference,
    expires_at=None,
    available_from=None,
    actor=None,
    metadata=None,
):
    wallet = locked_wallet(user)
    existing = CreditGrant.objects.filter(source_reference=reference).first()
    if existing:
        if (
            existing.wallet_id != wallet.pk
            or existing.units != units
            or existing.kind != kind
        ):
            raise ValidationError(
                "Credit source reference already used with different details."
            )
        return existing
    if type(units) is not int or units <= 0 or units > 10000000:
        raise ValidationError("Credit grants must be between 1 and 10000000 units.")
    now = timezone.now()
    available_from = available_from or now
    recovered = min(wallet.debt, units) if available_from <= now else 0
    wallet.debt -= recovered
    wallet.save(update_fields=["debt", "updated_at"])
    grant = CreditGrant.objects.create(
        wallet=wallet,
        kind=kind,
        source_reference=reference,
        units=units,
        remaining=units - recovered,
        expires_at=expires_at,
        available_from=available_from,
    )
    WalletEntry.objects.create(
        wallet=wallet,
        grant=grant,
        kind="refund" if kind == "refund" else "grant",
        units=units,
        metadata={"debt_recovered": recovered, **(metadata or {})},
    )
    audit(actor, "wallet.credit_granted", grant, {"kind": kind, "units": units})
    return grant


def available_grants(wallet):
    return wallet.grants.filter(
        available_from__lte=timezone.now(), remaining__gt=0
    ).filter(Q(expires_at__isnull=True) | Q(expires_at__gt=timezone.now()))


@transaction.atomic
def wallet_summary(user):
    wallet = locked_wallet(user)
    expire_grants(wallet)
    recover_debt(wallet)
    remaining = available_grants(wallet).aggregate(total=Sum("remaining"))["total"] or 0
    return {
        "balance": remaining - wallet.debt,
        "available_credits": max(0, remaining - wallet.debt),
        "debt": wallet.debt,
        "scheduled_credits": wallet.grants.filter(
            available_from__gt=timezone.now()
        ).aggregate(total=Sum("remaining"))["total"]
        or 0,
        "consumption_order": "Trial/promotional credits, then earliest expiry, then oldest purchased credits.",
        "trial_allocated": TrialAllocation.objects.filter(user=user).exists(),
    }


def trial_access(user, feature):
    row = TrialAllocation.objects.filter(
        user=user, grant__expires_at__gt=timezone.now()
    ).first()
    return bool(row and feature in row.entitlements)


@transaction.atomic
def claim_trial(user):
    from .services import FEATURES

    wallet = locked_wallet(user)
    old = TrialAllocation.objects.filter(user=user).first()
    if old:
        return old
    policy = platform_policy()
    if not policy.trial_enabled or not user.email_verified:
        raise PermissionDenied(
            "Trials require an enabled trial policy and a verified email address."
        )
    from universities.access import active_memberships

    professor = active_memberships(user).filter(role="faculty").exists()
    if not professor and not user.groups.filter(name="student").exists():
        raise PermissionDenied(
            "An eligible student or institution-confirmed professor account is required."
        )
    grant = grant_credits(
        user,
        50,
        "trial",
        f"trial:{user.pk}",
        timezone.now() + timedelta(days=policy.trial_valid_days),
    )
    return TrialAllocation.objects.create(
        user=wallet.user,
        grant=grant,
        segment="professor" if professor else "student",
        entitlements=sorted(FEATURES),
    )


def debit_wallet(user, usage):
    wallet = locked_wallet(user)
    expire_grants(wallet)
    recover_debt(wallet)
    rate = CreditPricing.objects.filter(feature=usage.feature).first()
    if rate and not rate.is_active:
        raise PermissionDenied("This metered feature is temporarily unavailable.")
    price = rate.units_per_operation if rate else platform_policy().default_credit_rate
    amount = usage.units * price
    grants = list(
        available_grants(wallet)
        .annotate(
            priority=Case(
                When(kind__in=["trial", "promotion"], then=Value(0)),
                default=Value(1),
                output_field=IntegerField(),
            )
        )
        .order_by("priority", "expires_at", "created_at", "id")
    )
    if wallet.debt or sum(row.remaining for row in grants) < amount:
        raise PermissionDenied(
            "Insufficient credits. Purchase a subscription or credit top-up."
        )
    for grant in grants:
        units = min(amount, grant.remaining)
        if units:
            grant.remaining -= units
            grant.save(update_fields=["remaining", "updated_at"])
            WalletEntry.objects.create(
                wallet=wallet,
                grant=grant,
                usage=usage,
                kind="consume",
                units=-units,
                metadata={
                    "feature": usage.feature,
                    "request_id": str(usage.request_id),
                    "rate": price,
                },
            )
            amount -= units
        if not amount:
            break


def refund_wallet(user, usage):
    for entry in usage.wallet_entries.filter(kind="consume").select_related("grant"):
        grant_credits(
            user,
            -entry.units,
            "refund",
            f"usage-refund:{entry.pk}",
            expires_at=entry.grant.expires_at,
            metadata={
                "original_usage_id": str(usage.pk),
                "original_grant_id": str(entry.grant_id),
            },
        )


def revoke_grant(grant, cumulative_units):
    wallet = CreditWallet.objects.get(pk=grant.wallet_id)
    expired = -(
        WalletEntry.objects.filter(grant=grant, kind="expire").aggregate(
            total=Sum("units")
        )["total"]
        or 0
    )
    difference = max(0, cumulative_units - expired) - max(
        0, grant.revoked_units - expired
    )
    if cumulative_units <= grant.revoked_units:
        return
    if cumulative_units > grant.units:
        raise ValidationError("Cannot revoke more credits than originally issued.")
    removed = min(grant.remaining, difference)
    wallet.debt += difference - removed
    wallet.save(update_fields=["debt", "updated_at"])
    grant.remaining -= removed
    grant.revoked_units = cumulative_units
    grant.save(update_fields=["remaining", "revoked_units", "updated_at"])
    if difference:
        WalletEntry.objects.create(
            wallet=wallet, grant=grant, kind="revoke", units=-difference
        )
