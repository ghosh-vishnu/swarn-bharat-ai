import json
from datetime import timedelta
from uuid import uuid4

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from ai_providers.adapters import Event
from ai_providers.models import TaskRoute
from ai_tutor.models import VoiceRequest
from documents.models import Document, Chunk
from knowledge.models import Topic
from prompts.models import PromptTemplate, PromptVersion
from subscriptions.models import CreditTransaction
from usage.models import UsageAttempt
from workspace.models import Note, NoteGeneration
from workspace.notes_services import execute_generation, recover_generations

pytestmark = pytest.mark.django_db


def client(user):
    api = APIClient(); api.force_authenticate(user)
    return api


def result(refs=None, **extra):
    refs = refs or ['S1']
    return {'title': 'Vector notes', 'sections': [{'heading': 'Key concept', 'body': 'Vectors represent inputs numerically.', 'source_ids': refs}],
            'key_points': [{'text': 'Use numeric representations.', 'source_ids': refs}],
            'definitions': [{'term': 'Embedding', 'definition': 'A numeric representation.', 'source_ids': refs}],
            'formulas': [{'title': 'Dot product', 'expression': 'a · b = Σ aᵢbᵢ', 'explanation': 'Multiply matching components and sum.', 'source_ids': refs}], **extra}


@pytest.fixture
def notes_setup(phase2, settings, monkeypatch):
    settings.SUBSCRIPTIONS_ENFORCED = False
    template = PromptTemplate.objects.create(task='notes', name='Notes')
    version = PromptVersion.objects.create(template=template, number=1, author=phase2['author'], reviewer=phase2['reviewer'], status='published', published_at=timezone.now(), tested_at=timezone.now(), instructions='Notes in $language at $level. Data: $context', variables=['context', 'language', 'level'])
    version.tested_fingerprint = version.fingerprint(); version.save()
    template.active_version = version; template.save()
    TaskRoute.objects.create(task='notes', model=phase2['model'], priority=1)
    queued = []
    monkeypatch.setattr('workspace.tasks.generate_note.delay', lambda job_id: queued.append(job_id))
    phase2['scripts'][phase2['model'].model_id] = [Event('delta', json.dumps(result(), ensure_ascii=False)), Event('done', input_tokens=20, output_tokens=30)]
    return phase2, client(phase2['student']), queued


def generate(api, **overrides):
    payload = {'request_id': str(uuid4()), 'sources': [{'kind': 'text', 'text': 'Embeddings represent inputs as vectors. Dot product: a · b = Σ aᵢbᵢ.'}], **overrides}
    response = api.post('/api/v1/notes/generate', payload, format='json')
    return payload, response


def test_manual_crud_private_and_optimistic_updates(academy_users):
    api, other = client(academy_users['student']), client(academy_users['author'])
    created = api.post('/api/v1/notes', {'title': 'My private notes', 'body': 'Read chapter one', 'tags': ['exam', 'exam'], 'ai_generated': True}, format='json')
    assert created.status_code == 201, created.data
    assert not created.data['ai_generated'] and created.data['tags'] == ['exam']
    path = f"/api/v1/notes/{created.data['id']}"
    assert other.get(path).status_code == 404
    assert other.patch(path, {'revision': 1, 'body': 'Tamper'}, format='json').status_code == 404
    assert other.delete(path).status_code == 404
    assert api.patch(path, {'body': 'No revision'}, format='json').status_code == 400
    updated = api.patch(path, {'revision': 1, 'body': 'Updated note', 'bookmarked': True}, format='json')
    assert updated.status_code == 200 and updated.data['revision'] == 2
    assert api.patch(path, {'revision': 1, 'body': 'Stale edit'}, format='json').status_code == 409
    assert api.get('/api/v1/notes?bookmarked=true&search=Updated').data['count'] == 1
    assert api.get('/api/v1/notes?bookmarked=invalid').status_code == 400
    assert api.delete(path + '?revision=1').status_code == 409
    assert api.delete(path + '?revision=2').status_code == 204


def test_generation_is_queued_idempotent_accounted_and_saved_once(notes_setup):
    setup, api, queued = notes_setup
    payload, response = generate(api, language='hi')
    assert response.status_code == 202, response.data
    assert response.data['state'] == 'queued' and not Note.objects.exists()
    assert len(queued) == 1
    assert api.post('/api/v1/notes/generate', payload, format='json').status_code == 202
    assert len(queued) == 1 and CreditTransaction.objects.filter(kind='consume', feature='notes_generate').count() == 1
    assert api.post('/api/v1/notes/generate', {**payload, 'title': 'Different'}, format='json').status_code == 409
    execute_generation(queued[0]); execute_generation(queued[0])
    status = api.get(f"/api/v1/notes/generations/{payload['request_id']}")
    assert status.status_code == 200, status.data
    assert status.data['state'] == 'completed', status.data
    assert status.data['note']['language'] == 'hi' and status.data['note']['content']['formulas'][0]['expression'] == 'a · b = Σ aᵢbᵢ'
    assert Note.objects.count() == 1 and UsageAttempt.objects.filter(feature='notes', status='completed').count() == 1
    job = NoteGeneration.objects.get(); assert job.snapshot == {} and job.payload == {}
    assert all('text' not in source for source in status.data['note']['sources'])
    assert client(setup['author']).get(f"/api/v1/notes/generations/{payload['request_id']}").status_code == 404


def test_delete_generated_note_cannot_be_resurrected_by_request_replay(notes_setup):
    setup, api, queued = notes_setup
    payload, response = generate(api)
    execute_generation(queued[0])
    note = Note.objects.get()
    assert api.delete(f'/api/v1/notes/{note.pk}').status_code == 204
    replay = api.post('/api/v1/notes/generate', payload, format='json')
    assert replay.status_code == 200 and replay.data['deleted'] and replay.data['note'] is None
    execute_generation(queued[0]); assert not Note.objects.exists()
    assert len(queued) == 1


def test_invalid_model_output_and_expiration_refund_exactly_once(notes_setup):
    setup, api, queued = notes_setup
    setup['scripts'][setup['model'].model_id] = [Event('delta', json.dumps(result(['S999']))), Event('done', input_tokens=5, output_tokens=10)]
    payload, response = generate(api)
    execute_generation(queued[0]); execute_generation(queued[0])
    job = NoteGeneration.objects.get(request_id=payload['request_id'])
    assert job.state == 'failed' and job.error_code == 'invalid_output' and not Note.objects.exists()
    assert CreditTransaction.objects.filter(request_id=job.request_id, kind='refund').count() == 1
    assert api.post('/api/v1/notes/generate', payload, format='json').data['state'] == 'failed'
    payload2, response2 = generate(api)
    NoteGeneration.objects.filter(request_id=payload2['request_id']).update(deadline=timezone.now() - timedelta(seconds=1))
    assert recover_generations() == 1 and recover_generations() == 0
    assert CreditTransaction.objects.filter(request_id=payload2['request_id'], kind='refund').count() == 1


def test_unconfigured_provider_and_queue_failure_do_not_leave_debits(notes_setup, settings, monkeypatch):
    setup, api, queued = notes_setup
    settings.AI_PROVIDER_KEYS = {}
    assert not api.get('/api/v1/notes/capabilities').data['generation_available']
    assert generate(api)[1].status_code == 503
    assert not NoteGeneration.objects.exists() and not CreditTransaction.objects.filter(feature='notes_generate').exists()
    settings.AI_PROVIDER_KEYS = {'openai': 'test-only'}
    def unavailable(*args): raise RuntimeError('queue unavailable')
    monkeypatch.setattr('workspace.tasks.generate_note.delay', unavailable)
    payload, response = generate(api)
    assert response.status_code == 503
    job = NoteGeneration.objects.get()
    assert job.state == 'failed' and job.error_code == 'queue_unavailable'
    assert CreditTransaction.objects.filter(feature='notes_generate', kind='refund').count() == 1


def test_topic_and_chapter_sources_are_reviewed_and_fenced(notes_setup):
    setup, api, queued = notes_setup
    chapter = Topic.objects.create(subject=setup['subject'], name='Vector chapter', slug='vector-chapter', node_type='chapter')
    setup['topic'].parent = chapter; setup['topic'].save()
    payload, response = generate(api, sources=[{'kind': 'chapter', 'id': str(chapter.pk)}])
    assert response.status_code == 202, response.data
    execute_generation(queued[0]); note = Note.objects.get()
    assert note.sources[0]['version_id'] == str(setup['version'].pk)
    payload2, response2 = generate(api, sources=[{'kind': 'topic', 'id': str(setup['topic'].pk)}])
    assert response2.status_code == 202
    setup['content'].is_active = False; setup['content'].save()
    execute_generation(queued[-1]); job = NoteGeneration.objects.get(request_id=payload2['request_id'])
    assert job.state == 'failed' and Note.objects.count() == 1


def make_document(owner, subject):
    doc = Document.objects.create(owner=owner, subject=subject, name='Private PDF', storage_key='private/test.pdf', file_type='pdf', size=100, sha256='a' * 64, state='completed', scan_status='clean', page_count=2)
    for page in [1, 2]:
        Chunk.objects.create(document=doc, generation=doc.generation, position=page-1, page=page, text=f'Page {page}: numerical vectors.', embedding=[0.1, 0.2, 0.3])
    return doc


def test_pdf_pages_ownership_scanning_and_generation_fences(notes_setup):
    setup, api, queued = notes_setup
    doc = make_document(setup['student'], setup['subject'])
    assert generate(client(setup['author']), sources=[{'kind': 'document', 'id': str(doc.pk)}])[1].status_code == 404
    assert generate(api, sources=[{'kind': 'document', 'id': str(doc.pk), 'page_to': 3}])[1].status_code == 400
    doc.scan_status = 'infected'; doc.save()
    assert generate(api, sources=[{'kind': 'document', 'id': str(doc.pk)}])[1].status_code == 400
    doc.scan_status = 'clean'; doc.save()
    payload, response = generate(api, sources=[{'kind': 'document', 'id': str(doc.pk), 'page_from': 2, 'page_to': 2}])
    assert response.status_code == 202, response.data
    execute_generation(queued[0]); assert Note.objects.get().sources[0]['page'] == 2
    payload2, response2 = generate(api, sources=[{'kind': 'document', 'id': str(doc.pk)}])
    doc.generation = uuid4(); doc.save()
    execute_generation(queued[-1]); assert NoteGeneration.objects.get(request_id=payload2['request_id']).state == 'failed'


def test_lecture_transcripts_are_owned_and_edits_are_labelled(notes_setup):
    setup, api, queued = notes_setup
    recording = VoiceRequest.objects.create(owner=setup['student'], request_id=uuid4(), kind='transcription', state='completed', input_hash='a' * 64, text='Original lecture text', deadline=timezone.now())
    assert generate(client(setup['author']), sources=[{'kind': 'lecture', 'id': str(recording.request_id)}])[1].status_code == 404
    payload, response = generate(api, sources=[{'kind': 'lecture', 'id': str(recording.request_id), 'text': 'Corrected lecture transcript'}])
    assert response.status_code == 202, response.data
    execute_generation(queued[0]); assert Note.objects.get().sources[0]['edited_transcript']


def test_map_reduce_covers_all_material_and_is_bounded(notes_setup, settings, monkeypatch):
    setup, api, queued = notes_setup
    settings.NOTES_BATCH_CHARS = 3000
    calls = []
    def pipeline(user, request_id, task, variables, question, **kwargs):
        context = json.loads(variables['context']); calls.append(context)
        refs = sorted({ref for piece in context['pieces'] for ref in piece['source_ids']})
        if context['stage'] == 'compress':
            return json.dumps({'pieces': [{'text': 'Compressed numeric vector material.', 'source_ids': refs}]})
        return json.dumps(result(refs))
    monkeypatch.setattr('workspace.notes_services.collect', pipeline)
    text = 'All source material must be included. ' * 250
    payload, response = generate(api, sources=[{'kind': 'text', 'text': text}])
    assert response.status_code == 202, response.data
    execute_generation(queued[0])
    job = NoteGeneration.objects.get()
    assert job.state == 'completed', job.error_code
    assert 1 < job.steps_completed <= settings.NOTES_MAX_STEPS
    initial = [part['text'] for call in calls if call['stage'] == 'compress' for part in call['pieces']]
    assert ''.join(initial) == text.strip()


def test_cancel_and_late_provider_success_cannot_save_a_note(notes_setup, monkeypatch):
    setup, api, queued = notes_setup
    payload, response = generate(api)
    def cancel_during_call(*args, **kwargs):
        response = api.post(f"/api/v1/notes/generations/{payload['request_id']}/cancel", {}, format='json')
        assert response.status_code == 200
        return json.dumps(result())
    monkeypatch.setattr('workspace.notes_services.collect', cancel_during_call)
    execute_generation(queued[0])
    job = NoteGeneration.objects.get()
    assert job.state == 'failed' and job.error_code == 'cancelled' and not Note.objects.exists()
    assert CreditTransaction.objects.filter(feature='notes_generate', kind='refund').count() == 1


def test_pending_jobs_reserve_storage_capacity(notes_setup, settings):
    setup, api, queued = notes_setup
    settings.NOTES_MAX_PER_USER = 1
    assert generate(api)[1].status_code == 202
    assert api.post('/api/v1/notes', {'title': 'Over limit', 'body': 'Text'}, format='json').status_code == 400
    assert generate(api)[1].status_code == 400
    execute_generation(queued[0])
    assert Note.objects.count() == 1


@pytest.mark.parametrize('style,structured', [
    ('comparison', {'comparison': {'columns': ['A', 'B'], 'rows': [{'aspect': 'Meaning', 'cells': ['One', 'Two'], 'source_ids': ['S1', 'S2']}]}}),
    ('diagram', {'diagram': {'nodes': [{'id': 'root', 'label': '<script>safe text</script>', 'source_ids': ['S1']}], 'edges': []}}),
    ('mind_map', {'mind_map': {'root': 'root', 'nodes': [{'id': 'root', 'label': 'Vectors', 'source_ids': ['S1']}, {'id': 'child', 'label': 'Embeddings', 'source_ids': ['S1']}], 'edges': [{'source': 'root', 'target': 'child'}]}}),
])
def test_comparisons_diagrams_and_mindmaps_are_structured_and_cited(notes_setup, style, structured):
    setup, api, queued = notes_setup
    sources = [{'kind': 'text', 'text': 'Vector concept A'}]
    if style == 'comparison': sources.append({'kind': 'text', 'text': 'Vector concept B'})
    refs = ['S1', 'S2'] if style == 'comparison' else ['S1']
    setup['scripts'][setup['model'].model_id] = [Event('delta', json.dumps(result(refs, **structured))), Event('done', input_tokens=20, output_tokens=30)]
    payload, response = generate(api, style=style, sources=sources)
    assert response.status_code == 202, response.data
    execute_generation(queued[0]); assert NoteGeneration.objects.get().state == 'completed'
    assert style in Note.objects.get().content


def test_graph_cycles_and_unknown_edges_are_rejected(notes_setup):
    setup, api, queued = notes_setup
    graph = {'root': 'root', 'nodes': [{'id': 'root', 'label': 'Root', 'source_ids': ['S1']}], 'edges': [{'source': 'root', 'target': 'missing'}]}
    setup['scripts'][setup['model'].model_id] = [Event('delta', json.dumps(result(mind_map=graph))), Event('done', input_tokens=5, output_tokens=5)]
    generate(api, style='mind_map'); execute_generation(queued[0])
    assert NoteGeneration.objects.get().state == 'failed' and not Note.objects.exists()


def test_generated_body_edits_remove_stale_structure_but_preserve_provenance(notes_setup):
    setup, api, queued = notes_setup
    generate(api); execute_generation(queued[0]); note = Note.objects.get()
    response = api.patch(f'/api/v1/notes/{note.pk}', {'revision': 1, 'body': 'My own corrected text'}, format='json')
    assert response.status_code == 200, response.data
    assert response.data['content'] == {} and response.data['user_edited'] and response.data['sources']


def test_source_mutation_during_generation_prevents_stale_notes(notes_setup, monkeypatch):
    setup, api, queued = notes_setup
    payload, response = generate(api, sources=[{'kind': 'topic', 'id': str(setup['topic'].pk)}])
    def changed_source(*args, **kwargs):
        setup['content'].is_active = False; setup['content'].save()
        return json.dumps(result())
    monkeypatch.setattr('workspace.notes_services.collect', changed_source)
    execute_generation(queued[0])
    job = NoteGeneration.objects.get()
    assert job.state == 'failed' and job.error_code == 'source_changed'
    assert not Note.objects.exists() and CreditTransaction.objects.filter(kind='refund', request_id=job.request_id).count() == 1


def test_prompt_fence_and_subscription_entitlements(notes_setup, settings):
    from common.generation import collect, GenerationUnavailable
    from subscriptions.models import Plan, Subscription
    setup, api, queued = notes_setup
    # The reusable generator checks the exact approved prompt before provider usage.
    with pytest.raises(GenerationUnavailable):
        collect(setup['student'], uuid4(), 'notes', {'context': '', 'language': 'en', 'level': 'beginner'}, 'Notes', expected_prompt_id=uuid4())
    assert not UsageAttempt.objects.filter(feature='notes').exists()
    settings.SUBSCRIPTIONS_ENFORCED = True
    plan = Plan.objects.create(subject=setup['subject'], name='Restricted', code='restricted-notes', duration_days=30, entitlements={'ai_chat': 10})
    subscription = Subscription.objects.create(user=setup['student'], plan=plan, subject=setup['subject'], status='active', starts_at=timezone.now()-timedelta(days=1), ends_at=timezone.now()+timedelta(days=29), entitlements=plan.entitlements)
    assert generate(api, subject=str(setup['subject'].pk))[1].status_code == 403
    assert not NoteGeneration.objects.exists()
    subscription.entitlements = {'notes_generate': 1}; subscription.save()
    payload, response = generate(api, subject=str(setup['subject'].pk))
    assert response.status_code == 202, response.data
    # Different input avoids duplicate-pending detection and must hit the paid quota.
    assert generate(api, subject=str(setup['subject'].pk), title='Another note')[1].status_code == 403
    assert CreditTransaction.objects.filter(kind='consume', feature='notes_generate').count() == 1
