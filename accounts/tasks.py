from celery import shared_task
from django.utils import timezone

from .models import PendingRegistration


@shared_task
def cleanup_pending_registrations():
    """Do not retain expired registration credentials or consumed challenges."""
    PendingRegistration.objects.filter(expires_at__lte=timezone.now()).delete()
