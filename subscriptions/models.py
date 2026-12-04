from django.conf import settings
from django.db import models

from common.models import TimestampedModel


class Plan(TimestampedModel):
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
    subscription = models.ForeignKey(Subscription, on_delete=models.PROTECT)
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
