from celery import shared_task

from .notifications import generate_reminders


@shared_task(autoretry_for=(Exception,), retry_backoff=True, max_retries=3)
def generate_student_reminders():
    return generate_reminders()


@shared_task(autoretry_for=(Exception,), retry_backoff=True, max_retries=3)
def generate_intelligent_reminders():
    from .notifications import generate_learning_reminders

    return generate_learning_reminders()


@shared_task
def recover_intelligence_reports():
    from .intelligence import recover_reports

    return recover_reports()


@shared_task
def dispatch_communications():
    from datetime import timedelta
    from django.utils import timezone
    from .communications import publish_announcement, queue_notification_emails, send_email_delivery
    from .models import Announcement, EmailDelivery, Notification
    from subscriptions.models import Subscription

    for pk in Announcement.objects.filter(state="queued").values_list("pk", flat=True)[:10]:
        publish_announcement(pk)
    for sub in Subscription.objects.filter(status="active", ends_at__gt=timezone.now(), ends_at__lte=timezone.now()+timedelta(days=3)):
        Notification.objects.get_or_create(owner=sub.user, deduplication_key=f"subscription-expiry:{sub.pk}:{sub.ends_at.isoformat()}",
            defaults={"kind": "subscription", "title": "Subscription expires soon", "body": f"Your subscription expires at {sub.ends_at.isoformat()}.",
                "expires_at": sub.ends_at, "action_url": "/api/v1/subscriptions"})
    queue_notification_emails()
    EmailDelivery.objects.filter(state="sending", lease_until__lt=timezone.now()).update(state="failed", error_code="smtp_delivery_uncertain")
    for pk in EmailDelivery.objects.filter(state__in=["pending", "failed"], attempts__lt=5).values_list("pk", flat=True)[:100]:
        send_email_delivery(pk)
