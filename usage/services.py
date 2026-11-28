from datetime import timezone as dt_timezone
from decimal import Decimal

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import models, transaction
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied, Throttled

from .models import UsageWindow


@transaction.atomic
def reserve(user):
    user = get_user_model().objects.select_for_update().get(pk=user.pk)
    if not user.is_active or user.status != "active":
        raise PermissionDenied("Account is not active.")
    day = timezone.now().astimezone(dt_timezone.utc).date()
    window, _ = UsageWindow.objects.get_or_create(user=user, day=day)
    if window.reserved_requests >= settings.AI_DAILY_REQUEST_LIMIT:
        raise Throttled(
            detail="Daily AI request safety limit reached. Resets at 00:00 UTC."
        )
    window.reserved_requests += 1
    window.save(update_fields=["reserved_requests", "updated_at"])
    return window.pk


def complete_reservation(window_id, successful):
    field = "successful_requests" if successful else "failed_requests"
    UsageWindow.objects.filter(pk=window_id).update(**{field: models.F(field) + 1})


def calculate_cost(attempt):
    values = [
        attempt.input_tokens,
        attempt.output_tokens,
        attempt.input_rate,
        attempt.output_rate,
    ]
    if any(value is None for value in values) or not attempt.currency:
        return None
    return (
        (
            Decimal(attempt.input_tokens) * attempt.input_rate
            + Decimal(attempt.output_tokens) * attempt.output_rate
        )
        / Decimal(1000000)
    ).quantize(Decimal("0.0000000001"))
