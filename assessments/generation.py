import hashlib
import json
from datetime import timedelta

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import transaction
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from ai_tutor.services import Conflict
from common.generation import collect, prepare
from knowledge.models import Subject, Topic, published_contents, visible_topic_ids
from subscriptions.services import consume, refund

from .models import Assessment, QuizGeneration
from .services import validate_generated


def generate_quiz(user, data):
    fingerprint = hashlib.sha256(
        json.dumps(data, sort_keys=True, default=str).encode()
    ).hexdigest()
    with transaction.atomic():
        get_user_model().objects.select_for_update().get(pk=user.pk)
        old = QuizGeneration.objects.filter(
            owner=user, request_id=data["request_id"]
        ).first()
        if old:
            if old.payload_hash != fingerprint:
                raise Conflict("Request key reused with different quiz settings.")
            if old.state == "running" and old.deadline > timezone.now():
                raise Conflict("Quiz generation is running.")
            if old.state == "running":
                old.state = "failed"
                old.error_code = "generation_expired"
                old.save()
                refund(user, "quiz_generate", old.request_id)
            return old
        if Assessment.objects.filter(owner=user, request_id=data['request_id']).exists():
            raise Conflict('Request key already used for assessment creation.')
        doc = None
        doc_generation = None
        source_scope = None
        topic = None
        subject = None
        topic_map = {}
        if data.get("subject_id"):
            subject = get_object_or_404(Subject, pk=data["subject_id"], is_active=True)
        if data.get("topic_id"):
            topic = get_object_or_404(
                Topic, pk=data["topic_id"], pk__in=visible_topic_ids()
            )
            if subject and topic.subject_id != subject.pk:
                raise ValidationError("Topic does not belong to the selected subject.")
            if subject is None:
                subject = topic.subject
        if data.get("document_id"):
            from documents.models import Chunk
            from documents.services import owned, scan_cleared

            doc = owned(user, data["document_id"])
            doc_generation = doc.generation
            if doc.subject_id:
                if subject and subject.pk != doc.subject_id:
                    raise ValidationError('Document does not belong to the selected subject.')
                subject = doc.subject
            if topic and doc.topic_id and topic.pk != doc.topic_id:
                raise ValidationError('Document does not belong to the selected topic.')
            if topic is None and doc.topic_id:
                topic = doc.topic
            if doc.state != "completed" or not scan_cleared(doc):
                raise Conflict("Document is not ready.")
            selected_chunks = list(Chunk.objects.filter(document=doc, generation=doc.generation).order_by('position')[:settings.RAG_SOURCE_LIMIT])
            context = '\n'.join(chunk.text for chunk in selected_chunks)
            source_scope = {'kind': 'document', 'document_id': str(doc.pk), 'generation': str(doc.generation),
                'pages_included': sorted({chunk.page for chunk in selected_chunks}), 'total_pages': doc.page_count,
                'truncated': doc.chunks.filter(generation=doc.generation).count() > len(selected_chunks)}
        elif topic:
            context = "\n".join(
                item.active_version.explanation
                for item in published_contents().filter(topic=topic)[:4]
            )[: settings.AI_SOURCE_MAX_CHARS * 4]
        elif subject:
            items = list(
                published_contents()
                .filter(topic__subject=subject)
                .order_by("topic_id", "id")[:8]
            )
            topic_map = {str(item.topic_id): item.topic for item in items}
            context = "\n".join(
                f"Topic ID={item.topic_id}: {item.active_version.explanation[: settings.AI_SOURCE_MAX_CHARS]}"
                for item in items
            )
        else:
            raise ValidationError("Select a topic or an owned document.")
        if not context.strip():
            raise ValidationError(
                "Reviewed content or processed document text is required."
            )
        variables = {
            "context": context,
            "language": data["language"],
            "level": data["difficulty"],
            "count": data["count"],
            "difficulty": data["difficulty"],
        }
        prepare("quiz", variables)
        if (
            QuizGeneration.objects.filter(
                owner=user, state="running", deadline__gt=timezone.now()
            ).count()
            >= settings.AI_MAX_CONCURRENT_CHATS
        ):
            raise Conflict("Too many quiz generations in progress.")
        consume(user, "quiz_generate", data["request_id"], subject=subject)
        job = QuizGeneration.objects.create(
            owner=user,
            request_id=data["request_id"],
            payload_hash=fingerprint,
            deadline=timezone.now()
            + timedelta(seconds=settings.AI_REQUEST_TIMEOUT_SECONDS + 30),
        )
    try:
        instructions = f'Generate exactly {data["count"]} distinct {data["difficulty"]} MCQs in {data["language"]} using only the context. Return ONLY JSON: {{"questions":[{{"text":"...","kind":"mcq","difficulty":"{data["difficulty"]}","options":["...","..."],"correct_answer":0,"explanation":"...","marks":1}}]}}. correct_answer is a zero-based option index. Do not include markdown.'
        if topic_map:
            instructions += " Each question MUST also include topic_id matching its source Topic ID in the context."
        text = collect(user, job.request_id, "quiz", variables, instructions)
        try:
            payload = json.loads(text)
        except (ValueError, TypeError):
            raise ValidationError("AI output was not valid JSON.") from None
        questions = validate_generated(payload, data["count"], topic)
        if topic_map:
            for question, original in zip(questions, payload["questions"], strict=True):
                assigned = topic_map.get(original.get("topic_id"))
                if not assigned:
                    raise ValidationError(
                        "Generated subject question has an invalid topic ID."
                    )
                question["topic_id"] = str(assigned.pk)
                question["subject_id"] = str(assigned.subject_id)
        if any(q["difficulty"] != data["difficulty"] for q in questions):
            raise ValidationError(
                "Generated difficulty differs from requested difficulty."
            )
        for question in questions:
            if subject:
                question['subject_id'] = str(subject.pk)
            if source_scope:
                question['source_scope'] = source_scope
        with transaction.atomic():
            active_user = get_user_model().objects.select_for_update().get(pk=user.pk)
            if not active_user.is_active or active_user.status != 'active':
                raise Conflict('Account access changed during generation.')
            if doc:
                from documents.models import Document
                current_doc = Document.objects.select_for_update().filter(pk=doc.pk, owner=user).first()
                if not current_doc or current_doc.generation != doc_generation or current_doc.state != 'completed' or not scan_cleared(current_doc):
                    raise Conflict('Document changed during generation. Use a new request ID.')
            if subject and not Subject.objects.filter(pk=subject.pk, is_active=True).exists():
                raise Conflict('Subject became unavailable during generation.')
            if topic and topic.pk not in visible_topic_ids():
                raise Conflict('Topic became unavailable during generation.')
            locked = QuizGeneration.objects.select_for_update().get(pk=job.pk)
            if locked.state != "running" or locked.deadline < timezone.now():
                raise Conflict("Generation has expired.")
            assessment = Assessment.objects.create(
                owner=user,
                title=data["title"],
                kind="quiz",
                duration_seconds=data["duration_seconds"],
                questions=questions,
                generated=True,
                request_id=job.request_id,
                generation_hash=fingerprint,
            )
            locked.assessment = assessment
            locked.state = "completed"
            locked.save()
            return locked
    except Exception:
        with transaction.atomic():
            get_user_model().objects.select_for_update().get(pk=user.pk)
            locked = QuizGeneration.objects.select_for_update().get(pk=job.pk)
            if locked.state == 'running':
                locked.state, locked.error_code = 'failed', 'quiz_generation_failed'
                locked.save(update_fields=['state', 'error_code', 'updated_at'])
                refund(user, 'quiz_generate', job.request_id)
        raise


@transaction.atomic
def expire_generation(pk):
    owner_id = QuizGeneration.objects.values_list('owner_id', flat=True).get(pk=pk)
    user = get_user_model().objects.select_for_update().get(pk=owner_id)
    job = QuizGeneration.objects.select_for_update().get(pk=pk)
    if job.state == 'running' and job.deadline <= timezone.now():
        job.state, job.error_code = 'failed', 'generation_expired'
        job.save(update_fields=['state', 'error_code', 'updated_at'])
        refund(user, 'quiz_generate', job.request_id)
