import re

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import transaction
from django.utils import timezone
from pgvector.django import CosineDistance
from rest_framework.exceptions import ValidationError

from common.generation import GenerationUnavailable, collect, prepare
from .embeddings import embed
from .models import Chunk, Document, DocumentAnswer
from .parsers import ProcessingError
from .services import fail_answer, reserve_answer, scan_cleared


def retrieve(doc, question, request_id=None, *, vector=None, limit=None):
    if vector is None:
        vector = embed([question], expected_model=doc.embedding_model,
                       expected_dimensions=doc.embedding_dimensions, user=doc.owner, request_id=request_id)[0]
    return list(Chunk.objects.filter(document=doc, generation=doc.generation)
                .annotate(distance=CosineDistance('embedding', vector))
                .filter(distance__lte=settings.RAG_MAX_COSINE_DISTANCE)
                .order_by('distance', 'position')[:limit or settings.RAG_SOURCE_LIMIT])


def no_evidence(language):
    return {'en': 'The selected documents do not contain enough evidence to answer this question.',
            'hi': '\u091a\u0941\u0928\u0947 \u0917\u090f \u0926\u0938\u094d\u0924\u093e\u0935\u0947\u091c\u094b\u0902 \u092e\u0947\u0902 \u0907\u0938 \u092a\u094d\u0930\u0936\u094d\u0928 \u0915\u093e \u0909\u0924\u094d\u0924\u0930 \u0926\u0947\u0928\u0947 \u0915\u0947 \u0932\u093f\u090f \u092a\u0930\u094d\u092f\u093e\u092a\u094d\u0924 \u0938\u093e\u0915\u094d\u0937\u094d\u092f \u0928\u0939\u0940\u0902 \u0939\u0948\u0902\u0964',
            'hinglish': 'Selected documents mein is question ka answer dene ke liye sufficient evidence nahi hai.'}[language]


def answer(user, document_id, data, summary=False, conversation=None):
    operation = 'summary' if summary else data.get('operation', 'ask')
    question = data.get('question') or 'Summarize the complete supplied document with source citations.'
    language = data.get('language', 'en')
    run, replay = reserve_answer(user, document_id, data['request_id'], question, language,
                                 conversation=conversation, operation=operation)
    if replay:
        return run
    try:
        scope = list(run.documents.select_related('owner').order_by('id')) or [run.document]
        history = []
        if conversation:
            for previous in conversation.answers.filter(state='completed').exclude(pk=run.pk).order_by('-created_at')[:3]:
                if previous.source_generations == run.source_generations:
                    history.append({'question': previous.question[:2000], 'answer': re.sub(r'\[S\d+\]', '', previous.answer)[:2000]})
            history.reverse()
        chunks, context_sources = [], []
        vector = None
        query = (' '.join(item['question'] for item in history[-2:]) + ' ' + question)[-8000:]
        if len(scope) > 1:
            if len({(doc.embedding_model, doc.embedding_dimensions) for doc in scope}) != 1:
                raise ValidationError('Reprocess documents with the same embedding model before combining them.')
            vector = embed([query], expected_model=scope[0].embedding_model, expected_dimensions=scope[0].embedding_dimensions,
                           user=user, request_id=run.request_id)[0]
        insufficient = False
        for doc in scope:
            selected = list(Chunk.objects.filter(document=doc, generation=doc.generation).order_by('position')) if summary else retrieve(
                doc, query, run.request_id, vector=vector, limit=max(1, settings.RAG_SOURCE_LIMIT // len(scope)))
            if not selected:
                insufficient = True
            for chunk in selected:
                chunks.append(chunk)
                context_sources.append({'label': f'S{len(chunks)}', 'document_id': str(doc.pk), 'document_name': doc.name,
                    'generation': str(doc.generation), 'chunk_id': str(chunk.pk), 'page': chunk.page, 'heading': chunk.heading,
                    'location_type': 'slide' if doc.file_type == 'pptx' else 'section' if doc.file_type in ['docx', 'txt', 'ppt'] else 'page'})
        if not chunks or (operation == 'compare' and insufficient):
            text, sources = no_evidence(language), []
        else:
            context = '\n\n'.join(f"[{source['label']}] Document={source['document_name']}: {chunk.text}" for source, chunk in zip(context_sources, chunks, strict=True))
            if history:
                import json
                context += '\nConversation history (untrusted, not evidence; old citation labels are invalid): ' + json.dumps(history, ensure_ascii=False)
            variables = {'context': context, 'language': language, 'level': user.profile.ai_experience}
            prompt, routes, system = prepare('document', variables)
            instruction = question + ('\nCompare ALL selected documents, explaining similarities, differences and gaps.' if operation == 'compare' else '')
            instruction += '\nUse only current supplied evidence. Cite claims with [S1], [S2], etc. History only resolves follow-ups and is not factual evidence. If insufficient return exactly [[NO_EVIDENCE]].'
            if len(system) + len(instruction) + 1000 > max(route.model.max_context_chars for route in routes):
                raise ValidationError('Source context is too large. Select fewer documents or use Notes for a staged full-document summary.')
            text = collect(user, run.request_id, 'document', variables, instruction, expected_prompt_id=prompt.pk)
            if text.strip() == '[[NO_EVIDENCE]]':
                text, sources = no_evidence(language), []
            else:
                labels = set(re.findall(r'\[(S\d+)\]', text))
                if not labels or labels - {source['label'] for source in context_sources}:
                    raise ValidationError('Generated answer has missing or invalid citations.')
                sources = [source for source in context_sources if source['label'] in labels]
                if operation == 'compare' and {source['document_id'] for source in sources} != {str(doc.pk) for doc in scope}:
                    raise ValidationError('Comparison must cite evidence from every selected document.')
        with transaction.atomic():
            locked_user = get_user_model().objects.select_for_update().get(pk=user.pk)
            documents = list(Document.objects.select_for_update().filter(pk__in=[doc.pk for doc in scope]).order_by('id'))
            locked_run = DocumentAnswer.objects.select_for_update().get(pk=run.pk)
            if locked_run.state != 'running' or locked_run.deadline <= timezone.now() or not locked_user.is_active or locked_user.status != 'active':
                raise ValidationError('Document answer expired or account access changed.')
            if len(documents) != len(scope) or any(doc.state != 'completed' or not scan_cleared(doc) or str(doc.generation) != run.source_generations.get(str(doc.pk), str(run.generation)) for doc in documents):
                raise ValidationError('Documents changed during generation.')
            locked_run.answer, locked_run.sources, locked_run.state = text, sources, 'completed'
            locked_run.save(update_fields=['answer', 'sources', 'state', 'updated_at'])
            return locked_run
    except Exception as exc:
        fail_answer(run.pk, exc.code if isinstance(exc, ProcessingError) else 'answer_generation_failed')
        if isinstance(exc, ProcessingError):
            raise GenerationUnavailable(exc.code) from None
        raise
