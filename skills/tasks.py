from celery import shared_task
from django.utils import timezone

from .assessment_services import expire_attempt
from .models import SkillAttempt


@shared_task
def expire_skill_attempts():
    for row in (
        SkillAttempt.objects.filter(state="running", deadline__lte=timezone.now())
        .select_related("owner")
        .iterator()
    ):
        expire_attempt(row.owner, row.pk)
