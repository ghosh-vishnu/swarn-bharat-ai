from datetime import timedelta

from celery import shared_task
from django.utils import timezone

from .models import TutorImage, VoiceRequest


@shared_task(autoretry_for=(Exception,), retry_backoff=True, max_retries=3)
def recover_tutor_media():
    from documents.storage import private_storage

    from .media import delete_image, finish_voice

    for job in VoiceRequest.objects.filter(
        state="running", deadline__lte=timezone.now()
    ).iterator():
        finish_voice(job.pk, False, error="voice_request_expired")
    for image in TutorImage.objects.filter(
        messages__isnull=True, created_at__lt=timezone.now() - timedelta(days=1)
    ).iterator():
        delete_image(image.owner, image.pk)
    for job in (
        VoiceRequest.objects.filter(
            kind="speech",
            state="completed",
            created_at__lt=timezone.now() - timedelta(days=7),
        )
        .exclude(storage_key="")
        .iterator()
    ):
        private_storage().delete(job.storage_key)
        VoiceRequest.objects.filter(pk=job.pk).update(
            storage_key="", error_code="audio_expired"
        )
