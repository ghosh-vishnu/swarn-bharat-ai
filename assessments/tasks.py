from celery import shared_task
from django.utils import timezone

from .models import Attempt, QuizGeneration
from .services import submit


@shared_task
def expire_attempts():
    for attempt in (
        Attempt.objects.filter(state="running", deadline__lte=timezone.now())
        .select_related("owner")
        .iterator()
    ):
        submit(attempt.owner, attempt.pk)


@shared_task
def recover_generations():
    from django.contrib.auth import get_user_model
    from django.db import transaction

    from subscriptions.services import refund

    for pk in QuizGeneration.objects.filter(
        state="running", deadline__lt=timezone.now()
    ).values_list("pk", flat=True):
        with transaction.atomic():
            owner_id = QuizGeneration.objects.values_list("owner_id", flat=True).get(
                pk=pk
            )
            get_user_model().objects.select_for_update().get(pk=owner_id)
            job = (
                QuizGeneration.objects.select_for_update()
                .select_related("owner")
                .get(pk=pk)
            )
            if job.state == "running":
                job.state = "failed"
                job.error_code = "generation_expired"
                job.save()
                refund(job.owner, "quiz_generate", job.request_id)
