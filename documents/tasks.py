import hashlib
import logging
import socket
from datetime import timedelta

from celery import shared_task
from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import transaction
from django.utils import timezone

from .embeddings import embed
from .models import Chunk, Document, ProcessingJob
from .parsers import ProcessingError, chunk_pages, extract, validate_file
from .storage import private_storage

logger = logging.getLogger(__name__)


def scan(data):
    if settings.DOCUMENT_SCAN_BACKEND == "development" and settings.DEBUG:
        return "development_unscanned"
    if settings.DOCUMENT_SCAN_BACKEND != "clamav":
        raise ProcessingError("malware_scanner_not_configured")
    with socket.create_connection(
        (settings.CLAMAV_HOST, settings.CLAMAV_PORT), timeout=30
    ) as client:
        client.settimeout(30)
        client.sendall(b"zINSTREAM\0")
        for offset in range(0, len(data), 65536):
            part = data[offset : offset + 65536]
            client.sendall(len(part).to_bytes(4, "big") + part)
        client.sendall(b"\0\0\0\0")
        result = b""
        while not result.endswith(b"\0") and len(result) < 4096:
            part = client.recv(4096)
            if not part:
                break
            result += part
    if b"FOUND" in result:
        raise ProcessingError("malware_detected")
    if not result.rstrip(b"\0").endswith(b"OK"):
        raise ProcessingError("malware_scan_failed")
    return "clean"


@shared_task(
    bind=True, acks_late=True, max_retries=3, soft_time_limit=600, time_limit=660
)
def process_document(self, job_id):
    with transaction.atomic():
        metadata = (
            ProcessingJob.objects.filter(pk=job_id)
            .values("document_id", "document__owner_id")
            .first()
        )
        if not metadata:
            return
        get_user_model().objects.select_for_update().get(
            pk=metadata["document__owner_id"]
        )
        doc = Document.objects.select_for_update().get(pk=metadata["document_id"])
        job = (
            ProcessingJob.objects.select_for_update()
            .select_related("document__owner")
            .filter(pk=job_id)
            .first()
        )
        if not job or job.state in {"completed", "failed"}:
            return
        if doc.generation != job.generation or doc.state == "deleting":
            return
        if job.lease_until and job.lease_until > timezone.now():
            return
        if job.attempts >= settings.DOCUMENT_MAX_PROCESS_ATTEMPTS:
            job.state = "failed"
            job.error_code = "processing_retries_exhausted"
            job.lease_until = None
            job.save()
            doc.state = "failed"
            doc.error_code = job.error_code
            doc.save()
            from subscriptions.services import refund

            refund(doc.owner, "document_process", job.generation)
            return
        job.state = "processing"
        job.attempts += 1
        job.lease_until = timezone.now() + timedelta(seconds=700)
        job.save()
        doc.state = "processing"
        doc.save(update_fields=["state", "updated_at"])
    scan_status = 'failed'
    try:
        with private_storage().open(doc.storage_key, "rb") as file:
            data = file.read(settings.DOCUMENT_MAX_BYTES + 1)
        if hashlib.sha256(data).hexdigest() != doc.sha256:
            raise ProcessingError("file_integrity_failed")
        scan_status = scan(data)
        validate_file(data, doc.file_type)
        pages = extract(data, doc.file_type)
        chunks = chunk_pages(pages)
        vectors = embed(
            [c["text"] for c in chunks], user=doc.owner, request_id=job.generation
        )
        with transaction.atomic():
            active_owner = get_user_model().objects.select_for_update().get(pk=doc.owner_id)
            locked = (
                Document.objects.select_for_update()
                .filter(pk=doc.pk, generation=job.generation)
                .exclude(state="deleting")
                .first()
            )
            if not locked:
                return
            active_job = ProcessingJob.objects.select_for_update().get(pk=job.pk)
            if active_job.attempts != job.attempts or active_job.state != "processing":
                return
            if not active_owner.is_active or active_owner.status != 'active':
                raise ProcessingError('account_inactive')
            locked.chunks.all().delete()
            Chunk.objects.bulk_create(
                [
                    Chunk(document=locked, generation=job.generation, embedding=v, **c)
                    for c, v in zip(chunks, vectors, strict=True)
                ]
            )
            locked.state = "completed"
            locked.error_code = ""
            locked.scan_status = scan_status
            locked.page_count = max(p[0] for p in pages)
            locked.embedding_model = settings.EMBEDDING_MODEL
            locked.embedding_dimensions = settings.EMBEDDING_DIMENSIONS
            locked.save()
            ProcessingJob.objects.filter(pk=job.pk).update(
                state="completed", lease_until=None, error_code=""
            )
    except Exception as exc:
        import requests

        code = (
            exc.code
            if isinstance(exc, ProcessingError)
            else "document_processing_failed"
        )
        transient = isinstance(
            exc, (OSError, TimeoutError, requests.ConnectionError, requests.Timeout)
        ) or (
            isinstance(exc, requests.HTTPError)
            and exc.response is not None
            and (exc.response.status_code == 429 or exc.response.status_code >= 500)
        )
        retry_needed = False
        with transaction.atomic():
            get_user_model().objects.select_for_update().get(pk=doc.owner_id)
            locked = (
                Document.objects.select_for_update()
                .filter(pk=doc.pk, generation=job.generation)
                .exclude(state="deleting")
                .first()
            )
            if not locked:
                return
            active_job = ProcessingJob.objects.select_for_update().get(pk=job.pk)
            if active_job.attempts != job.attempts or active_job.state != "processing":
                return
            retry_needed = (
                transient and job.attempts < settings.DOCUMENT_MAX_PROCESS_ATTEMPTS
            )
            locked.state = active_job.state = "pending" if retry_needed else "failed"
            locked.error_code = active_job.error_code = (
                "temporary_dependency_failure" if retry_needed else code
            )
            if not retry_needed:
                locked.scan_status = (
                    "infected" if code == "malware_detected" else scan_status
                )
            active_job.lease_until = None
            locked.save()
            active_job.save()
            if not retry_needed:
                from subscriptions.services import refund

                refund(doc.owner, "document_process", job.generation)
        if retry_needed:
            raise self.retry(
                exc=ProcessingError("temporary_dependency_failure"),
                countdown=min(30 * 2 ** (job.attempts - 1), 300),
            )
        logger.warning(
            "Document processing failed",
            extra={"job_id": str(job.pk), "error_code": code},
        )


@shared_task(bind=True, autoretry_for=(OSError,), retry_backoff=True, max_retries=5)
def cleanup_document(self, document_id):
    doc = Document.objects.filter(pk=document_id, state="deleting").first()
    if doc:
        private_storage().delete(doc.storage_key)
        doc.delete()


@shared_task
def recover_document_jobs():
    from .services import enqueue

    for pk in Document.objects.filter(state="deleting").values_list("pk", flat=True):
        cleanup_document.delay(str(pk))
    for job in ProcessingJob.objects.filter(
        state__in=["pending", "processing"]
    ).select_related("document"):
        if job.lease_until is None or job.lease_until < timezone.now():
            enqueue(job.pk)


@shared_task
def recover_document_answers():
    from subscriptions.services import refund

    from .models import DocumentAnswer

    for pk in DocumentAnswer.objects.filter(
        state="running", deadline__lt=timezone.now()
    ).values_list("pk", flat=True):
        with transaction.atomic():
            metadata = (
                DocumentAnswer.objects.filter(pk=pk)
                .values("owner_id", "document_id")
                .first()
            )
            if not metadata:
                continue
            owner = (
                get_user_model()
                .objects.select_for_update()
                .get(pk=metadata["owner_id"])
            )
            if (
                not Document.objects.select_for_update()
                .filter(pk=metadata["document_id"])
                .exists()
            ):
                continue
            answer = (
                DocumentAnswer.objects.select_for_update()
                .filter(pk=pk, state="running")
                .first()
            )
            if answer:
                answer.state = "failed"
                answer.error_code = "request_expired"
                answer.save()
                refund(owner, "document_qa", answer.request_id)
