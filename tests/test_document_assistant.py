import uuid
from datetime import timedelta

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone
from rest_framework.test import APIClient

from documents.models import DocumentAnswer, DocumentConversation
from documents.rag import answer
from documents.services import delete, upload
from documents.tasks import process_document
from tests.test_documents import document_setup  # Shared private storage and approved model fixture.

pytestmark = pytest.mark.django_db


@pytest.fixture
def ready_documents(academy_users, document_setup, monkeypatch):
    monkeypatch.setattr('documents.rag.embed', lambda *args, **kwargs: [[1, 0, 0]])
    result = []
    for name in ['first', 'second']:
        doc = upload(academy_users['student'], SimpleUploadedFile(f'{name}.txt', b'Vectors represent data.'))
        process_document.run(str(doc.jobs.get().pk))
        doc.refresh_from_db()
        result.append(doc)
    return result


def client_for(user):
    client = APIClient()
    client.force_authenticate(user)
    return client


def test_history_alias_filter_private_text_and_admin_permissions(academy_users, ready_documents, monkeypatch):
    doc = ready_documents[0]
    monkeypatch.setattr('documents.rag.collect', lambda *args, **kwargs: 'Numeric data. [S1]')
    client = client_for(academy_users['student'])
    key = str(uuid.uuid4())
    response = client.post(f'/api/v1/documents/{doc.pk}/ask', {'question': 'Vectors?', 'request_id': key}, format='json')
    assert response.status_code == 200
    for route in ['answers', 'messages']:
        result = client.get(f'/api/v1/documents/{doc.pk}/{route}?request_id={key}')
        assert result.json()['data']['count'] == 1
    assert client.get(f'/api/v1/documents/{doc.pk}/answers?request_id=bad').status_code == 400
    text = client.get(f'/api/v1/documents/{doc.pk}/text?q=vectors')
    assert text.json()['data']['count'] == 1
    assert 'embedding' not in text.json()['data']['results'][0]
    assert client.get(f'/api/v1/documents/{doc.pk}/text?source_page=-1').status_code == 400
    other = client_for(academy_users['author'])
    assert other.get(f'/api/v1/documents/{doc.pk}/answers').status_code == 404
    assert other.get(f'/api/v1/documents/{doc.pk}/text').status_code == 404
    assert client.get('/api/v1/admin/documents/runtime').status_code == 403
    admin = client_for(academy_users['admin'])
    assert admin.get('/api/v1/admin/documents?state=completed').json()['data']['count'] == 2
    assert admin.get(f'/api/v1/documents/{doc.pk}/preview').status_code == 404
    assert 'embedding_configured' in admin.get('/api/v1/admin/documents/runtime').json()['data']


def test_conversation_comparison_replay_and_owner_scope(academy_users, ready_documents, monkeypatch):
    user = academy_users['student']
    client = client_for(user)
    result = client.post('/api/v1/document-conversations', {'title': 'Compare vectors', 'documents': [str(doc.pk) for doc in ready_documents]}, format='json')
    assert result.status_code == 201
    conversation = DocumentConversation.objects.get(pk=result.json()['data']['id'])
    monkeypatch.setattr('documents.rag.collect', lambda *args, **kwargs: 'Both describe vectors. [S1] [S2]')
    payload = {'request_id': str(uuid.uuid4()), 'question': 'Compare the documents', 'operation': 'compare'}
    url = f'/api/v1/document-conversations/{conversation.pk}'
    response = client.post(url + '/ask', payload, format='json')
    assert response.status_code == 200
    assert {source['document_id'] for source in response.json()['data']['sources']} == {str(doc.pk) for doc in ready_documents}
    assert client.post(url + '/ask', payload, format='json').json()['data']['id'] == response.json()['data']['id']
    assert client.get(url + '/answers').json()['data']['count'] == 1
    other = client_for(academy_users['author'])
    assert other.get(url).status_code == 404
    assert other.post(url + '/ask', payload, format='json').status_code == 404
    assert client.patch(url, {'documents': [str(ready_documents[0].pk)]}, format='json').status_code == 400


def test_comparison_rejects_missing_document_citation(academy_users, ready_documents, monkeypatch):
    from rest_framework.exceptions import ValidationError
    conversation = DocumentConversation.objects.create(owner=academy_users['student'], title='Comparison')
    conversation.documents.set(ready_documents)
    monkeypatch.setattr('documents.rag.collect', lambda *args, **kwargs: 'One source only. [S1]')
    key = uuid.uuid4()
    with pytest.raises(ValidationError):
        answer(academy_users['student'], ready_documents[0].pk, {'request_id': key, 'question': 'Compare', 'operation': 'compare'}, conversation=conversation)
    assert DocumentAnswer.objects.get(request_id=key).state == 'failed'


def test_reprocessing_during_answer_never_publishes_stale_result(academy_users, ready_documents, monkeypatch):
    from rest_framework.exceptions import ValidationError
    doc = ready_documents[0]
    def generate(*args, **kwargs):
        type(doc).objects.filter(pk=doc.pk).update(generation=uuid.uuid4())
        return 'Stale answer. [S1]'
    monkeypatch.setattr('documents.rag.collect', generate)
    key = uuid.uuid4()
    with pytest.raises(ValidationError):
        answer(academy_users['student'], doc.pk, {'request_id': key, 'question': 'Vectors?'})
    run = DocumentAnswer.objects.get(request_id=key)
    assert run.state == 'failed' and not run.answer


def test_followup_history_is_untrusted_and_only_current_generation(academy_users, ready_documents, monkeypatch):
    conversation = DocumentConversation.objects.create(owner=academy_users['student'], title='Follow-up')
    conversation.documents.set(ready_documents)
    contexts = []
    def generate(user, request_id, task, variables, instruction, **kwargs):
        contexts.append(variables['context'])
        return 'Vectors. [S1] [S2]'
    monkeypatch.setattr('documents.rag.collect', generate)
    for question in ['Explain vectors', 'Give an example']:
        answer(academy_users['student'], ready_documents[0].pk, {'request_id': uuid.uuid4(), 'question': question}, conversation=conversation)
    assert 'Conversation history (untrusted' in contexts[1] and 'Explain vectors' in contexts[1]


def test_clean_scan_preserved_when_embedding_fails(academy_users, document_setup, monkeypatch):
    from documents.parsers import ProcessingError
    def broken(*args, **kwargs):
        raise ProcessingError('embedding_not_configured')
    monkeypatch.setattr('documents.tasks.embed', broken)
    doc = upload(academy_users['student'], SimpleUploadedFile('lecture.txt', b'Vectors are numeric representations.'))
    process_document.run(str(doc.jobs.get().pk))
    doc.refresh_from_db()
    assert doc.state == 'failed' and doc.scan_status == 'clean'


def test_expired_answer_is_finalized_before_document_deletion(academy_users, ready_documents, monkeypatch):
    from documents.services import reserve_answer
    from documents.tasks import cleanup_document
    monkeypatch.setattr(cleanup_document, 'delay', lambda *args: None)
    run, _ = reserve_answer(academy_users['student'], ready_documents[0].pk, uuid.uuid4(), 'Vectors?', 'en')
    DocumentAnswer.objects.filter(pk=run.pk).update(deadline=timezone.now() - timedelta(seconds=1))
    delete(academy_users['student'], ready_documents[0].pk)
    assert not DocumentAnswer.objects.filter(pk=run.pk).exists()


def test_text_requires_successful_scanned_processing(academy_users, document_setup):
    doc = upload(academy_users['student'], SimpleUploadedFile('pending.txt', b'Pending text'))
    client = client_for(academy_users['student'])
    assert client.get(f'/api/v1/documents/{doc.pk}/text').status_code == 409
    assert client.get(f'/api/v1/documents/{doc.pk}/preview').status_code == 403


def test_capabilities_never_expose_provider_credentials(academy_users, settings):
    settings.EMBEDDING_API_KEY = 'secret-sentinel'
    response = client_for(academy_users['student']).get('/api/v1/documents/capabilities')
    assert response.status_code == 200
    assert 'secret-sentinel' not in str(response.data)
