import hashlib
import logging
import uuid
from datetime import timedelta
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.db import transaction
from django.db.models import Q, Sum
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from ai_tutor.services import Conflict
from subscriptions.services import consume, refund

from .models import Document, DocumentAnswer, ProcessingJob
from .parsers import ProcessingError, validate_file
from .storage import private_storage

logger = logging.getLogger(__name__)


def scan_cleared(doc):
    return doc.scan_status == "clean" or (
        settings.DEBUG
        and settings.DOCUMENT_SCAN_BACKEND == "development"
        and doc.scan_status == "development_unscanned"
    )


def owned(user, pk):
    return get_object_or_404(
        Document.objects.exclude(state="deleting"), owner=user, pk=pk
    )


def enqueue(job_id):
    from .tasks import process_document

    try:
        process_document.delay(str(job_id))
    except Exception:
        # Durable pending job survives a broker outage; maintenance task re-dispatches it.
        logger.warning(
            "Document job queue unavailable; pending job retained",
            extra={"job_id": str(job_id)},
        )


def upload(user, file, classification=None):
    extension = Path(file.name).suffix.lower().lstrip(".")
    if (
        extension not in {"pdf", "docx", "ppt", "pptx", "txt"}
        or file.size > settings.DOCUMENT_MAX_BYTES
    ):
        raise ValidationError("Unsupported document format or file too large.")
    data = file.read(settings.DOCUMENT_MAX_BYTES + 1)
    try:
        validate_file(data, extension)
    except ProcessingError as exc:
        raise ValidationError(exc.code) from None
    key = f"{user.pk}/{uuid.uuid4().hex}.{extension}"
    storage = private_storage()
    key = storage.save(key, ContentFile(data))
    try:
        with transaction.atomic():
            user = get_user_model().objects.select_for_update().get(pk=user.pk)
            used = (
                Document.objects.filter(owner=user).aggregate(total=Sum("size"))[
                    "total"
                ]
                or 0
            )
            if used + len(data) > settings.DOCUMENT_USER_STORAGE_BYTES:
                raise ValidationError("Document storage limit reached.")
            doc = Document.objects.create(
                owner=user,
                name=Path(file.name).name[:200],
                storage_key=key,
                file_type=extension,
                size=len(data),
                sha256=hashlib.sha256(data).hexdigest(),
                **(classification or {}),
            )
            consume(user, "document_process", doc.generation, subject=doc.subject_id)
            job = ProcessingJob.objects.create(document=doc, generation=doc.generation)
            transaction.on_commit(lambda: enqueue(job.pk))
            from reporting.services import audit

            audit(user, "document.upload", doc, {"size": len(data), "type": extension})
            return doc
    except Exception:
        storage.delete(key)
        raise


@transaction.atomic
def reprocess(user, pk):
    get_user_model().objects.select_for_update().get(pk=user.pk)
    doc = get_object_or_404(Document.objects.select_for_update(), owner=user, pk=pk)
    if doc.state in {"pending", "processing", "deleting"}:
        raise Conflict("Document already processing or deleting.")
    doc.generation = uuid.uuid4()
    consume(user, "document_process", doc.generation, subject=doc.subject_id)
    doc.state = "pending"
    doc.error_code = ""
    doc.save()
    job = ProcessingJob.objects.create(document=doc, generation=doc.generation)
    transaction.on_commit(lambda: enqueue(job.pk))
    return doc


@transaction.atomic
def delete(user, pk):
    get_user_model().objects.select_for_update().get(pk=user.pk)
    doc = get_object_or_404(Document.objects.select_for_update(), owner=user, pk=pk)
    if DocumentAnswer.objects.filter(Q(document=doc) | Q(documents=doc), state="running", deadline__gt=timezone.now()).exists():
        raise Conflict("Wait for active document answers before deleting.")
    for run in DocumentAnswer.objects.filter(Q(document=doc) | Q(documents=doc), state='running').distinct():
        fail_answer(run.pk, 'request_expired')
    doc.state = "deleting"
    doc.save(update_fields=["state", "updated_at"])
    doc.chunks.all().delete()
    DocumentAnswer.objects.filter(Q(document=doc) | Q(documents=doc)).delete()
    doc.conversations.all().delete()
    from reporting.services import audit

    audit(user, "document.delete", doc)
    if doc.jobs.filter(
        generation=doc.generation, state__in=["pending", "processing"]
    ).exists():
        refund(user, "document_process", doc.generation)
    from .tasks import cleanup_document

    def dispatch_cleanup():
        try:
            cleanup_document.delay(str(doc.pk))
        except Exception:
            logger.warning(
                "Document cleanup retained for recovery",
                extra={"document_id": str(doc.pk)},
            )

    transaction.on_commit(dispatch_cleanup)


@transaction.atomic
def reserve_answer(user, document_id, request_id, question, language, *, conversation=None, operation='ask'):
    get_user_model().objects.select_for_update().get(pk=user.pk)
    if conversation:
        from .models import DocumentConversation
        conversation = get_object_or_404(DocumentConversation.objects.select_for_update(), owner=user, pk=conversation.pk)
    doc = get_object_or_404(
        Document.objects.select_for_update(), owner=user, pk=document_id
    )
    scope = list(conversation.documents.order_by('id')) if conversation else [doc]
    scope = list(Document.objects.select_for_update().filter(owner=user, pk__in=[item.pk for item in scope]).order_by('id'))
    raw = f"{document_id}|{question}|{language}"
    if conversation or operation != 'ask':
        raw += f"|{getattr(conversation, 'pk', '')}|{operation}|{','.join(str(item.pk) for item in scope)}"
    fingerprint = hashlib.sha256(raw.encode()).hexdigest()
    old = DocumentAnswer.objects.filter(owner=user, request_id=request_id).first()
    if old:
        if old.payload_hash != fingerprint:
            raise Conflict("Request key already used with different content.")
        if old.state == "running":
            if old.deadline < timezone.now():
                old.state = "failed"
                old.error_code = "request_expired"
                old.save()
                refund(user, "document_qa", request_id)
                return old, True
            raise Conflict("Document answer is already running.")
        return old, True
    if not scope or any(item.state != 'completed' for item in scope):
        raise Conflict("Document is not ready.")
    if any(not scan_cleared(item) for item in scope):
        raise Conflict("Document requires a clean malware scan before use.")
    if (
        DocumentAnswer.objects.filter(
            owner=user, state="running", deadline__gt=timezone.now()
        ).count()
        >= settings.AI_MAX_CONCURRENT_CHATS
    ):
        raise Conflict("Too many document answers in progress.")
    from subscriptions.models import CreditTransaction

    if CreditTransaction.objects.filter(
        user=user, feature="document_qa", request_id=request_id
    ).exists():
        raise Conflict("Deleted document history already used this request key.")
    if len({item.subject_id for item in scope if item.subject_id}) > 1:
        raise ValidationError('Conversation documents must belong to one subject.')
    subject_id = next((item.subject_id for item in scope if item.subject_id), None)
    consume(user, "document_qa", request_id, subject=subject_id)
    answer = DocumentAnswer.objects.create(
        document=doc,
        owner=user,
        request_id=request_id,
        payload_hash=fingerprint,
        question=question,
        generation=doc.generation,
        conversation=conversation,
        kind=operation,
        source_generations={str(item.pk): str(item.generation) for item in scope},
        deadline=timezone.now()
        + timedelta(seconds=settings.AI_REQUEST_TIMEOUT_SECONDS + 30),
    )
    answer.documents.set(scope)
    return answer, False


@transaction.atomic
def fail_answer(answer_id, code):
    owner_id = DocumentAnswer.objects.filter(pk=answer_id).values_list('owner_id', flat=True).first()
    if not owner_id:
        return
    user = get_user_model().objects.select_for_update().get(pk=owner_id)
    run = DocumentAnswer.objects.select_for_update().filter(pk=answer_id, state='running').first()
    if run:
        run.state, run.error_code = 'failed', code
        run.save(update_fields=['state', 'error_code', 'updated_at'])
        refund(user, 'document_qa', run.request_id)
