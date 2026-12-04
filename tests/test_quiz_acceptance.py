import uuid
from datetime import timedelta

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from assessments.models import Assessment, Attempt, Question, QuizGeneration, Response
from assessments.services import review_question
from knowledge.models import Subject, Topic

pytestmark = pytest.mark.django_db


def client(user):
    result = APIClient()
    result.force_authenticate(user)
    return result


@pytest.fixture
def quiz_setup(phase2, settings):
    settings.SUBSCRIPTIONS_ENFORCED = False
    questions = []
    for text in ['Vectors', 'Embeddings']:
        question = Question.objects.create(topic=phase2['topic'], author=phase2['author'], kind='mcq',
            difficulty='beginner', text=text, options=['Numeric values', 'File format'], correct_answer=0,
            explanation='An explanation', marks=2, sources=[{'title': 'Original', 'license': 'Owned', 'attribution': 'Academy'}])
        review_question(phase2['author'], question.pk, 'submit')
        review_question(phase2['reviewer'], question.pk, 'publish')
        questions.append(question)
    return phase2 | {'questions': questions}


def create(setup, *, admin=False, **changes):
    payload = {'request_id': str(uuid.uuid4()), 'title': 'Acceptance quiz', 'kind': 'mock',
        'duration_seconds': 60, 'negative_marks': '0.50', 'question_ids': [str(q.pk) for q in setup['questions']], **changes}
    response = client(setup['admin'] if admin else setup['student']).post('/api/v1/quizzes', payload, format='json')
    assert response.status_code == 201, response.json()
    return response.json()['data'], payload


def start(setup, assessment):
    response = client(setup['student']).post('/api/v1/tests', {'assessment_id': assessment['id'], 'request_id': str(uuid.uuid4())}, format='json')
    assert response.status_code == 201, response.json()
    return response.json()['data']


def test_private_creation_idempotence_and_publishing_permissions(quiz_setup):
    setup = quiz_setup
    assessment, payload = create(setup)
    api = client(setup['student'])
    assert api.post('/api/v1/quizzes', payload, format='json').json()['data']['id'] == assessment['id']
    assert api.post('/api/v1/quizzes', {**payload, 'title': 'Different'}, format='json').status_code == 409
    assert api.post('/api/v1/quizzes', {**payload, 'request_id': str(uuid.uuid4()), 'published': True}, format='json').status_code == 403
    assert client(setup['author']).get(f"/api/v1/quizzes/{assessment['id']}").status_code == 404
    assert api.post('/api/v1/admin/assessments', payload, format='json').status_code == 403


def test_admin_publish_and_archive_preserve_attempt_snapshot(quiz_setup):
    setup = quiz_setup
    assessment, _ = create(setup, admin=True)
    admin = client(setup['admin'])
    url = f"/api/v1/admin/assessments/{assessment['id']}"
    assert admin.post(url + '/publish', {}, format='json').status_code == 200
    attempt = start(setup, assessment)
    assert admin.post(url + '/archive', {}, format='json').status_code == 200
    assert client(setup['student']).get(f"/api/v1/quizzes/{assessment['id']}").status_code == 404
    assert client(setup['student']).get(f"/api/v1/tests/{attempt['id']}").status_code == 200
    assert Attempt.objects.get(pk=attempt['id']).questions[0]['correct_answer'] == 0


def test_batch_autosave_revision_replay_clear_and_atomic_failure(quiz_setup):
    setup = quiz_setup
    assessment, _ = create(setup)
    attempt = start(setup, assessment)
    api = client(setup['student'])
    url = f"/api/v1/tests/{attempt['id']}/responses"
    first, second = [str(q.pk) for q in setup['questions']]
    rows = [{'question_id': first, 'answer': 0, 'marked_for_review': True, 'revision': 1},
            {'question_id': second, 'answer': 1, 'marked_for_review': False, 'revision': 1}]
    assert api.patch(url, {'responses': rows}, format='json').status_code == 200
    assert api.patch(url, {'responses': rows}, format='json').status_code == 200
    broken = [{**rows[0], 'answer': 1, 'revision': 2}, {**rows[1], 'revision': 8}]
    assert api.patch(url, {'responses': broken}, format='json').status_code == 409
    assert Response.objects.get(attempt_id=attempt['id'], question_id=first).answer == 0
    assert api.patch(url, {'responses': [rows[0], rows[0]]}, format='json').status_code == 400
    assert api.patch(url, {'responses': [{**rows[0], 'answer': True}]}, format='json').status_code == 400
    assert api.patch(url, {'responses': [{**rows[0], 'answer': None, 'revision': 2}]}, format='json').status_code == 200
    assert Response.objects.get(attempt_id=attempt['id'], question_id=first).answer is None


def test_server_deadline_finalizes_only_saved_answers(quiz_setup):
    setup = quiz_setup
    assessment, _ = create(setup)
    attempt = start(setup, assessment)
    api = client(setup['student'])
    url = f"/api/v1/tests/{attempt['id']}"
    assert 'server_time' in attempt and 'correct_answer' not in attempt['questions'][0]
    assert api.get(url + '/result').status_code == 409
    payload = {'question_id': str(setup['questions'][0].pk), 'answer': 0, 'marked_for_review': True, 'revision': 1}
    api.patch(url + '/responses', {'responses': [payload]}, format='json')
    Attempt.objects.filter(pk=attempt['id']).update(deadline=timezone.now() - timedelta(seconds=1))
    assert api.patch(url + '/responses', {'responses': [{**payload, 'answer': 1, 'revision': 2}]}, format='json').status_code == 409
    score = api.get(url + '/result').json()['data']
    assert score['expired'] and score['correct'] == 1 and score['unanswered'] == 1 and score['score'] == '2.00'
    assert score['percentage'] == '50.00' and score['subject_performance'][0]['score'] == '2.00'
    assert api.post(url + '/submit', {}, format='json').json()['data'] == score


def test_negative_marking_and_ownership(quiz_setup):
    setup = quiz_setup
    assessment, _ = create(setup)
    attempt = start(setup, assessment)
    url = f"/api/v1/tests/{attempt['id']}"
    other = client(setup['author'])
    assert other.get(url).status_code == 404
    assert other.post(url + '/submit', {}, format='json').status_code == 404
    assert other.patch(url + '/responses', {'responses': [{'question_id': str(setup['questions'][0].pk), 'answer': 0, 'revision': 1}]}, format='json').status_code == 404
    api = client(setup['student'])
    assert api.patch(url + f"/responses/{setup['questions'][0].pk}", {'answer': 1, 'revision': 1}, format='json').status_code == 200
    score = api.post(url + '/submit', {}, format='json').json()['data']
    assert score['score'] == '-0.50' and score['incorrect'] == 1 and score['unanswered'] == 1


def test_creation_rejects_mixed_subjects_and_invalid_penalty(quiz_setup):
    setup = quiz_setup
    subject = Subject.objects.create(name='Other', slug='other-quiz')
    topic = Topic.objects.create(subject=subject, name='Other topic', slug='other-topic')
    Question.objects.filter(pk=setup['questions'][1].pk).update(topic=topic)
    api = client(setup['student'])
    body = {'title': 'Mixed', 'kind': 'quiz', 'duration_seconds': 60, 'question_ids': [str(q.pk) for q in setup['questions']]}
    assert api.post('/api/v1/quizzes', body, format='json').status_code == 400
    assert api.post('/api/v1/quizzes', {**body, 'question_ids': [str(setup['questions'][0].pk)], 'negative_marks': 3}, format='json').status_code == 400


def test_generation_status_expires_and_is_private(quiz_setup):
    setup = quiz_setup
    key = uuid.uuid4()
    job = QuizGeneration.objects.create(owner=setup['student'], request_id=key, payload_hash='x'*64,
        deadline=timezone.now() - timedelta(seconds=1))
    api = client(setup['student'])
    assert api.get(f'/api/v1/quizzes/generations/{key}').json()['data']['state'] == 'failed'
    assert api.get(f'/api/v1/quizzes/generations/{job.pk}').json()['data']['state'] == 'failed'
    assert client(setup['author']).get(f'/api/v1/quizzes/generations/{key}').status_code == 404
    assert api.get('/api/v1/quizzes/generations/' + '-'*36).status_code == 400
    assert api.get('/api/v1/quizzes/capabilities').status_code == 200
