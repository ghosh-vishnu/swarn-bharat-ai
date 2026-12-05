from django.conf import settings
from django.db import models
from django.utils import timezone

from common.models import TimestampedModel


class Plan(TimestampedModel):
    segment = models.CharField(max_length=12, choices=[("student", "Student"), ("professor", "Professor")], default="student")
    billing_cycle = models.CharField(max_length=12, choices=[("monthly", "Monthly"), ("annual", "Annual"), ("custom", "Custom")], default="custom")
    included_credits = models.PositiveIntegerField(default=0)
    subject = models.ForeignKey(
        "knowledge.Subject",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="subscription_plans",
    )
    name = models.CharField(max_length=100)
    code = models.SlugField(unique=True)
    is_active = models.BooleanField(default=True)
    price = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    currency = models.CharField(max_length=3, blank=True)
    duration_days = models.PositiveIntegerField()
    entitlements = models.JSONField(default=dict)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(duration_days__gt=0), name="plan_positive_duration"
            ),
            models.CheckConstraint(
                condition=models.Q(price__isnull=True) | models.Q(price__gte=0),
                name="plan_nonnegative_price",
            ),
        ]


class Subscription(TimestampedModel):
    paid_order = models.OneToOneField("PurchaseOrder", null=True, on_delete=models.PROTECT, related_name="purchased_subscription")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    plan = models.ForeignKey(Plan, on_delete=models.PROTECT)
    subject = models.ForeignKey(
        "knowledge.Subject",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="subscriptions",
    )
    status = models.CharField(
        max_length=20,
        choices=[
            (x, x) for x in ["pending", "active", "suspended", "cancelled", "expired"]
        ],
        default="pending",
    )
    starts_at = models.DateTimeField()
    ends_at = models.DateTimeField()
    entitlements = models.JSONField(default=dict)
    cancel_at_end = models.BooleanField(default=False)
    promotional = models.BooleanField(default=False)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(ends_at__gt=models.F("starts_at")),
                name="subscription_valid_period",
            ),
            models.UniqueConstraint(
                fields=["user", "subject"],
                condition=models.Q(status="active", subject__isnull=False),
                name="one_active_subscription_per_subject",
            ),
            models.UniqueConstraint(
                fields=["user"],
                condition=models.Q(status="active", subject__isnull=True),
                name="one_active_legacy_subscription",
            ),
        ]
        indexes = [models.Index(fields=["user", "status", "ends_at"])]


class CreditTransaction(TimestampedModel):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    subscription = models.ForeignKey(Subscription, null=True, on_delete=models.PROTECT)
    subject = models.ForeignKey(
        "knowledge.Subject",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="credit_transactions",
    )
    feature = models.CharField(max_length=40)
    request_id = models.UUIDField()
    units = models.IntegerField()
    kind = models.CharField(
        max_length=12, choices=[("consume", "Consume"), ("refund", "Refund")]
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["user", "feature", "request_id", "kind"],
                name="unique_credit_operation",
            ),
            models.CheckConstraint(
                condition=models.Q(kind="consume", units__gt=0)
                | models.Q(kind="refund", units__lt=0),
                name="credit_units_sign",
            ),
        ]
        indexes = [models.Index(fields=["subscription", "feature"])]


class Payment(TimestampedModel):
    subscription = models.ForeignKey(Subscription, null=True, on_delete=models.PROTECT)
    order = models.OneToOneField("PurchaseOrder", null=True, on_delete=models.PROTECT, related_name="payment")
    refunded_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    renewed_subscription = models.ForeignKey(
        Subscription, null=True, on_delete=models.PROTECT, related_name="+"
    )
    external_reference = models.CharField(max_length=200, unique=True)
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    currency = models.CharField(max_length=3)
    status = models.CharField(
        max_length=16,
        choices=[(s, s) for s in ["pending", "paid", "failed", "refunded"]],
    )

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(amount__gte=0), name="payment_nonnegative"
            )
        ]


class CreditWallet(TimestampedModel):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    debt = models.PositiveIntegerField(default=0)


class CreditGrant(TimestampedModel):
    wallet = models.ForeignKey(CreditWallet, on_delete=models.PROTECT, related_name="grants")
    source_reference = models.CharField(max_length=200, unique=True)
    kind = models.CharField(max_length=20, choices=[(s, s) for s in ["trial", "subscription", "topup", "promotion", "adjustment", "refund"]])
    units = models.PositiveIntegerField()
    remaining = models.PositiveIntegerField()
    revoked_units = models.PositiveIntegerField(default=0)
    expires_at = models.DateTimeField(null=True)
    available_from = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [models.CheckConstraint(condition=models.Q(remaining__lte=models.F("units"), revoked_units__lte=models.F("units")), name="credit_grant_valid_remaining")]


class WalletEntry(TimestampedModel):
    wallet = models.ForeignKey(CreditWallet, on_delete=models.PROTECT, related_name="entries")
    grant = models.ForeignKey(CreditGrant, on_delete=models.PROTECT)
    usage = models.ForeignKey(CreditTransaction, null=True, on_delete=models.PROTECT, related_name="wallet_entries")
    kind = models.CharField(max_length=12, choices=[(s, s) for s in ["grant", "consume", "refund", "expire", "revoke"]])
    units = models.IntegerField()
    metadata = models.JSONField(default=dict)

    class Meta:
        ordering = ["-created_at", "-id"]
        constraints = [models.UniqueConstraint(fields=["grant", "usage", "kind"], name="unique_wallet_usage_entry"),
            models.CheckConstraint(condition=models.Q(kind__in=["grant", "refund"], units__gt=0)|models.Q(kind__in=["consume", "expire", "revoke"], units__lt=0), name="wallet_entry_valid_sign")]


class TrialAllocation(TimestampedModel):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    grant = models.OneToOneField(CreditGrant, on_delete=models.PROTECT)
    segment = models.CharField(max_length=12)
    entitlements = models.JSONField()


class CreditPricing(TimestampedModel):
    feature = models.CharField(max_length=40, unique=True)
    units_per_operation = models.PositiveIntegerField()
    is_active = models.BooleanField(default=True)

    class Meta:
        constraints = [models.CheckConstraint(condition=models.Q(units_per_operation__gt=0), name="positive_credit_pricing")]


class CreditPack(TimestampedModel):
    code = models.SlugField(unique=True)
    name = models.CharField(max_length=100)
    credits = models.PositiveIntegerField()
    price = models.DecimalField(max_digits=12, decimal_places=2)
    currency = models.CharField(max_length=3, default="INR")
    validity_days = models.PositiveIntegerField(null=True, blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["price", "id"]
        constraints = [models.CheckConstraint(condition=models.Q(credits__gt=0, price__gt=0), name="credit_pack_positive_values")]


class PurchaseOrder(TimestampedModel):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    request_id = models.UUIDField()
    payload_hash = models.CharField(max_length=64)
    plan = models.ForeignKey(Plan, null=True, on_delete=models.PROTECT)
    pack = models.ForeignKey(CreditPack, null=True, on_delete=models.PROTECT)
    provider_order_id = models.CharField(max_length=100, unique=True, null=True)
    state = models.CharField(max_length=20, choices=[(s, s) for s in ["creating", "ready", "paid", "failed", "uncertain", "review_required", "refunded"]], default="creating")
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    currency = models.CharField(max_length=3)
    snapshot = models.JSONField()
    error_code = models.CharField(max_length=40, blank=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        constraints = [models.UniqueConstraint(fields=["user", "request_id"], name="unique_purchase_request"),
            models.CheckConstraint(condition=models.Q(plan__isnull=False, pack__isnull=True)|models.Q(plan__isnull=True, pack__isnull=False), name="purchase_one_product")]


class PaymentWebhook(TimestampedModel):
    event_id = models.CharField(max_length=200, unique=True)
    payload_hash = models.CharField(max_length=64)
    event_type = models.CharField(max_length=100)
    processed = models.BooleanField(default=False)


class Invoice(TimestampedModel):
    payment = models.OneToOneField(Payment, on_delete=models.PROTECT)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    number = models.CharField(max_length=100, unique=True)
    snapshot = models.JSONField()

    class Meta:
        ordering = ["-created_at", "-id"]
