from celery import shared_task
from django.utils import timezone

from .models import CommunicationAssessment
from .services import fail_assessment


@shared_task
def recover_assessments():
    ids = CommunicationAssessment.objects.filter(
        state="running", deadline__lte=timezone.now()
    ).values_list("pk", flat=True)
    for pk in ids.iterator():
        fail_assessment(pk, "assessment_expired")
