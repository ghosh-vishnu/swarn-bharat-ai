from celery import shared_task
from django.utils import timezone

from .models import Feedback
from .services import fail_feedback


@shared_task
def recover_feedback():
    for pk in (
        Feedback.objects.filter(state="running", deadline__lte=timezone.now())
        .values_list("pk", flat=True)
        .iterator()
    ):
        fail_feedback(pk, "feedback_expired")
    from .generation import fail_generation
    from .models import ProjectGeneration

    for pk in (
        ProjectGeneration.objects.filter(state="running", deadline__lte=timezone.now())
        .values_list("pk", flat=True)
        .iterator()
    ):
        fail_generation(pk, "generation_expired")
