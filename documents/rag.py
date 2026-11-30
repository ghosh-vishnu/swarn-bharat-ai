import re

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import transaction
from pgvector.django import CosineDistance
from rest_framework.exceptions import ValidationError

from common.generation import collect
from subscriptions.services import refund

from .embeddings import embed
from .models import Chunk, Document, DocumentAnswer
from .parsers import ProcessingError
from .services import reserve_answer


def retrieve(doc, question, request_id=None):
    vector = embed(
        [question],
        expected_model=doc.embedding_model,
        expected_dimensions=doc.embedding_dimensions,
        user=doc.owner,
        request_id=request_id,
    )[0]
    return list(
        Chunk.objects.filter(document=doc, generation=doc.generation)
        .annotate(distance=CosineDistance("embedding", vector))
        .filter(distance__lte=settings.RAG_MAX_COSINE_DISTANCE)
        .order_by("distance", "position")[: settings.RAG_SOURCE_LIMIT]
    )


def answer(user, document_id, data, summary=False):
    question = (
        data.get("question")
        or "Summarize the supplied document, covering its main ideas and citing sources."
    )
    language = data.get("language", "en")
    run, replay = reserve_answer(
        user, document_id, data["request_id"], question, language
    )
    if replay:
        return run
    try:
        doc = run.document
        if summary:
            chunks = list(
                Chunk.objects.filter(document=doc, generation=doc.generation)
                .only("id", "page", "heading", "text", "position")
                .order_by("position")
            )
        else:
            chunks = retrieve(doc, question, run.request_id)
        if not chunks:
            text = {
                "en": "The document does not contain enough evidence to answer this question.",
                "hi": "इस प्रश्न का उत्तर देने के लिए दस्तावेज़ में पर्याप्त जानकारी नहीं है।",
                "hinglish": "Is question ka answer dene ke liye document mein sufficient information nahi hai.",
            }[language]
            sources = []
        else:
            sources = [
                {
                    "label": f"S{i}",
                    "chunk_id": str(c.pk),
                    "page": c.page,
                    "heading": c.heading,
                    "location_type": "slide"
                    if doc.file_type == "pptx"
                    else "section"
                    if doc.file_type in {"docx", "txt", "ppt"}
                    else "page",
                }
                for i, c in enumerate(chunks, 1)
            ]
            context = "\n\n".join(
                f"[{s['label']}] {c.text}" for s, c in zip(sources, chunks, strict=True)
            )
            if summary:
                from common.generation import prepare

                _, routes, system = prepare(
                    "document",
                    {
                        "context": context,
                        "language": language,
                        "level": user.profile.ai_experience,
                    },
                )
                if len(system) + len(question) + 1000 > max(
                    route.model.max_context_chars for route in routes
                ):
                    raise ValidationError(
                        "Full document summary exceeds the configured model context. Configure a larger-context model or use a smaller document."
                    )
            text = collect(
                user,
                run.request_id,
                "document",
                {
                    "context": context,
                    "language": language,
                    "level": user.profile.ai_experience,
                },
                question
                + "\nUse only supplied evidence. Cite every answer with [S1], [S2], etc. If evidence is insufficient return exactly [[NO_EVIDENCE]].",
            )
            if text.strip() == "[[NO_EVIDENCE]]":
                text = {
                    "en": "The document does not contain enough evidence to answer this question.",
                    "hi": "दस्तावेज़ में पर्याप्त जानकारी नहीं है।",
                    "hinglish": "Document mein sufficient information nahi hai.",
                }[language]
                sources = []
            else:
                labels = set(re.findall(r"\[(S\d+)\]", text))
                if not labels or labels - {s["label"] for s in sources}:
                    raise ValidationError(
                        "Generated answer has missing or invalid citations."
                    )
                sources = [s for s in sources if s["label"] in labels]
        with transaction.atomic():
            get_user_model().objects.select_for_update().get(pk=user.pk)
            locked = Document.objects.select_for_update().get(pk=doc.pk)
            locked_run = DocumentAnswer.objects.select_for_update().get(pk=run.pk)
            from django.utils import timezone

            if locked_run.state != "running" or locked_run.deadline < timezone.now():
                raise ValidationError("Document answer expired.")
            if locked.state != "completed" or locked.generation != run.generation:
                raise ValidationError("Document changed during generation.")
            run.answer = text
            run.sources = sources
            run.state = "completed"
            run.save()
        return run
    except Exception as exc:
        DocumentAnswer.objects.filter(pk=run.pk).update(
            state="failed",
            error_code=exc.code
            if isinstance(exc, ProcessingError)
            else "answer_generation_failed",
        )
        refund(user, "document_qa", run.request_id)
        if isinstance(exc, ProcessingError):
            from common.generation import GenerationUnavailable

            raise GenerationUnavailable(exc.code) from None
        raise
