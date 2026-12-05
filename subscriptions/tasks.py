from celery import shared_task
from django.utils import timezone

from .models import Subscription


@shared_task
def expire_subscriptions():
    count = Subscription.objects.filter(
        status="active", ends_at__lte=timezone.now()
    ).update(status="expired")
    from accounts.models import User
    from .payments import advance_paid_periods
    for user in User.objects.filter(pk__in=Subscription.objects.filter(paid_order__isnull=False, status="pending", starts_at__lte=timezone.now()).values("user_id")):
        advance_paid_periods(user)
    return count
