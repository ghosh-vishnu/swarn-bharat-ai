import uuid

import pytest
from rest_framework.test import APIClient

from assessments.models import PracticeAnswer, Question
from knowledge.models import Topic

pytestmark = pytest.mark.django_db


def client(user):
    result = APIClient()
    result.force_authenticate(user)
    return result


def payload(setup, **changes):
    return {'topic': str(setup['topic'].pk), 'kind': 'mcq', 'difficulty': 'beginner',
            'text': 'What is a vector?', 'options': ['Numeric values', 'A file format'],
            'correct_answer': 0, 'explanation': 'Vectors contain numeric values.', 'marks': '2.00',
            'tags': ['vectors'], 'sources': [{'title': 'Original work', 'license': 'Owned', 'attribution': 'Academy'}], **changes}


def create(setup, **changes):
    result = client(setup['author']).post('/api/v1/admin/questions', payload(setup, **changes), format='json')
    assert result.status_code == 201, result.json()
    return result.json()['data']


def publish(setup, question):
    url = f"/api/v1/admin/questions/{question['id']}"
    assert client(setup['author']).post(url + '/submit', {}, format='json').status_code == 200
    response = client(setup['reviewer']).post(url + '/publish', {}, format='json')
    assert response.status_code == 200, response.json()
    return response.json()['data']


def test_crud_review_and_public_solution_secrecy(phase2):
    draft = create(phase2)
    url = f"/api/v1/admin/questions/{draft['id']}"
    student = client(phase2['student'])
    assert student.get(f"/api/v1/questions/{draft['id']}").status_code == 404
    assert student.get('/api/v1/admin/questions').status_code == 403
    assert student.post(url + '/submit', {}, format='json').status_code == 403
    author = client(phase2['author'])
    assert author.post(url + '/submit', {}, format='json').status_code == 200
    assert author.post(url + '/publish', {}, format='json').status_code == 409
    assert author.patch(url, {'explanation': 'Changed during review'}, format='json').status_code == 400
    reviewer = client(phase2['reviewer'])
    assert reviewer.post(url + '/publish', {}, format='json').status_code == 200
    public = student.get(f"/api/v1/questions/{draft['id']}").json()['data']
    assert not {'correct_answer', 'explanation', 'sources', 'review_note', 'author', 'reviewer'} & public.keys()
    assert public['subject'] == str(phase2['subject'].pk)
    assert reviewer.delete(url).status_code == 204
    assert student.get(f"/api/v1/questions/{draft['id']}").status_code == 404
    assert Question.objects.get(pk=draft['id']).status == 'archived'


def test_rejected_edit_restores_draft_and_requires_new_independent_review(phase2):
    question = create(phase2)
    url = f"/api/v1/admin/questions/{question['id']}"
    author, reviewer = client(phase2['author']), client(phase2['reviewer'])
    author.post(url + '/submit', {}, format='json')
    assert reviewer.post(url + '/reject', {}, format='json').status_code == 400
    rejected = reviewer.post(url + '/reject', {'note': 'Clarify the wording'}, format='json').json()['data']
    assert rejected['status'] == 'rejected'
    saved = author.patch(url, {'text': 'What does a numerical vector represent?', 'expected_updated_at': rejected['updated_at']}, format='json')
    assert saved.status_code == 200
    current = saved.json()['data']
    assert current['status'] == 'draft' and current['reviewer'] is None and not current['review_note']


def test_stale_editor_update_never_overwrites_current_question(phase2):
    question = create(phase2)
    url = f"/api/v1/admin/questions/{question['id']}"
    api = client(phase2['author'])
    assert api.patch(url, {'text': 'A newer question', 'expected_updated_at': question['updated_at']}, format='json').status_code == 200
    assert api.patch(url, {'text': 'Stale overwrite', 'expected_updated_at': question['updated_at']}, format='json').status_code == 409
    assert Question.objects.get(pk=question['id']).text == 'A newer question'


@pytest.mark.parametrize('kind', ['short', 'descriptive', 'numerical', 'technical'])
def test_written_kinds_are_reviewed_and_not_falsely_auto_scored(phase2, settings, kind):
    settings.SUBSCRIPTIONS_ENFORCED = False
    question = publish(phase2, create(phase2, kind=kind, options=[], correct_answer='42'))
    api = client(phase2['student'])
    key = str(uuid.uuid4())
    request = {'request_id': key, 'answer': '42'}
    url = f"/api/v1/questions/{question['id']}/attempt"
    result = api.post(url, request, format='json')
    assert result.status_code == 200
    assert result.json()['data']['correct'] is None
    assert result.json()['data']['evaluation'] == 'self_review'
    assert api.post(url, request, format='json').json()['data']['id'] == result.json()['data']['id']
    assert api.post(url, {**request, 'answer': 'different'}, format='json').status_code == 409
    assert PracticeAnswer.objects.filter(question_id=question['id']).count() == 1


def test_bulk_import_is_atomic_and_duplicates_are_rejected(phase2):
    api = client(phase2['author'])
    good, bad = payload(phase2), payload(phase2, text='Invalid question', correct_answer=99)
    response = api.post('/api/v1/admin/questions/bulk-import', {'questions': [good, bad]}, format='json')
    assert response.status_code == 400 and Question.objects.count() == 0
    response = api.post('/api/v1/admin/questions/bulk-import', {'questions': [good, {**good, 'text': '  WHAT is a VECTOR?  '}]}, format='json')
    assert response.status_code == 400 and Question.objects.count() == 0
    response = api.post('/api/v1/admin/questions/bulk-import', {'questions': [good, payload(phase2, text='What are embeddings?')]}, format='json')
    assert response.status_code == 201 and Question.objects.filter(status='draft', author=phase2['author']).count() == 2
    assert api.post('/api/v1/admin/questions/bulk-import', {'questions': []}, format='json').status_code == 400


def test_public_admin_filters_and_invalid_values(phase2):
    chapter = Topic.objects.create(subject=phase2['subject'], name='Vectors chapter', slug='vectors-chapter', node_type='chapter')
    phase2['topic'].parent = chapter
    phase2['topic'].save()
    question = publish(phase2, create(phase2))
    create(phase2, text='Draft remains private')
    api = client(phase2['student'])
    for query in [f"subject={phase2['subject'].pk}", f'chapter={chapter.pk}', f"topic={phase2['topic'].pk}", 'difficulty=beginner', 'kind=mcq', 'tag=vectors', 'search=vector']:
        response = api.get('/api/v1/questions?' + query)
        assert response.status_code == 200
        assert [row['id'] for row in response.json()['data']['results']] == [question['id']]
    assert api.get('/api/v1/questions?subject=bad').status_code == 400
    assert api.get('/api/v1/questions?kind=unsupported').status_code == 400
    admin = client(phase2['reviewer'])
    assert admin.get('/api/v1/admin/questions?status=draft').json()['data']['count'] == 1
    assert admin.get('/api/v1/admin/questions?status=published').json()['data']['count'] == 1


def test_publication_checks_active_taxonomy_and_source_rights(phase2):
    question = create(phase2, sources=[])
    url = f"/api/v1/admin/questions/{question['id']}"
    author, reviewer = client(phase2['author']), client(phase2['reviewer'])
    assert author.post(url + '/submit', {}, format='json').status_code == 200
    assert reviewer.post(url + '/publish', {}, format='json').status_code == 400
    question = create(phase2, text='Inactive topic question')
    url = f"/api/v1/admin/questions/{question['id']}"
    assert author.post(url + '/submit', {}, format='json').status_code == 200
    phase2['subject'].is_active = False
    phase2['subject'].save()
    assert reviewer.post(url + '/publish', {}, format='json').status_code == 400


def test_source_url_and_answer_bounds(phase2):
    api = client(phase2['author'])
    assert api.post('/api/v1/admin/questions', payload(phase2, sources=[{'title': 'Unsafe', 'license': 'Owned', 'attribution': 'Academy', 'url': 'javascript:alert(1)'}]), format='json').status_code == 400
    assert api.post('/api/v1/admin/questions', payload(phase2, kind='short', options=[], correct_answer='x' * 12001), format='json').status_code == 400
