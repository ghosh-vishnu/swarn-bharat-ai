from datetime import timedelta

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from knowledge.models import Subject, Topic
from student_tools.models import StudyPlan, StudyTask

pytestmark = pytest.mark.django_db


def client(user):
    result = APIClient()
    result.force_authenticate(user)
    return result


@pytest.fixture
def planner(phase2):
    api = client(phase2['student'])
    start = timezone.localdate() - timedelta(days=1)
    response = api.post('/api/v1/study-plans', {'title': 'Exam revision', 'goal': 'Understand vectors',
        'subject': str(phase2['subject'].pk), 'starts_on': start.isoformat(),
        'ends_on': (start + timedelta(days=14)).isoformat(), 'exam_date': (start + timedelta(days=15)).isoformat()}, format='json')
    assert response.status_code == 201, response.json()
    plan = response.json()['data']
    task = api.post('/api/v1/study-tasks', {'plan': plan['id'], 'title': 'Read vectors',
        'topic': str(phase2['topic'].pk), 'scheduled_on': start.isoformat(), 'estimated_minutes': 45}, format='json')
    assert task.status_code == 201, task.json()
    return phase2 | {'api': api, 'plan': plan, 'task': task.json()['data'], 'start': start}


def test_progress_counts_overdue_and_completion(planner):
    setup = planner
    api, plan, task = setup['api'], setup['plan'], setup['task']
    response = api.get('/api/v1/study-plans/' + plan['id']).json()['data']
    assert response['tasks_count'] == 1 and response['overdue_tasks'] == 1 and response['total_minutes'] == 45
    assert response['completed_tasks'] == response['skipped_tasks'] == 0
    completed = api.patch('/api/v1/study-tasks/' + task['id'], {'status': 'completed'}, format='json').json()['data']
    assert completed['completed_at']
    edited = api.patch('/api/v1/study-tasks/' + task['id'], {'title': 'Reviewed vectors'}, format='json').json()['data']
    assert edited['completed_at'] == completed['completed_at']
    response = api.get('/api/v1/study-plans/' + plan['id']).json()['data']
    assert response['completed_tasks'] == 1 and response['overdue_tasks'] == 0
    reopened = api.patch('/api/v1/study-tasks/' + task['id'], {'status': 'planned'}, format='json').json()['data']
    assert reopened['completed_at'] is None


def test_daily_weekly_filters_are_inclusive_and_private(planner):
    setup = planner
    api, plan, start = setup['api'], setup['plan'], setup['start']
    end = start + timedelta(days=6)
    api.post('/api/v1/study-tasks', {'plan': plan['id'], 'title': 'End of week', 'scheduled_on': end.isoformat()}, format='json')
    prefix = f"/api/v1/study-tasks?plan={plan['id']}"
    assert api.get(prefix + f'&date_from={start}&date_to={end}').json()['data']['count'] == 2
    assert api.get(prefix + f'&scheduled_on={start}').json()['data']['count'] == 1
    assert api.get(prefix + f'&date_from={end}&date_to={start}').status_code == 400
    assert api.get(prefix + '&date_from=bad').status_code == 400
    assert client(setup['author']).get(prefix).json()['data']['count'] == 0


def test_subject_changes_cannot_invalidate_existing_task_topics(planner):
    subject = Subject.objects.create(name='Physics', slug='planner-physics')
    response = planner['api'].patch('/api/v1/study-plans/' + planner['plan']['id'], {'subject': str(subject.pk)}, format='json')
    assert response.status_code == 400
    assert StudyPlan.objects.get(pk=planner['plan']['id']).subject_id == planner['subject'].pk


def test_plan_lifecycle_requires_resolved_tasks_and_reopen(planner):
    api, plan, task = planner['api'], planner['plan'], planner['task']
    url = '/api/v1/study-plans/' + plan['id']
    task_url = '/api/v1/study-tasks/' + task['id']
    assert api.patch(url, {'status': 'completed'}, format='json').status_code == 400
    assert api.patch(task_url, {'status': 'skipped'}, format='json').status_code == 200
    assert api.patch(url, {'status': 'completed'}, format='json').status_code == 200
    assert api.patch(task_url, {'status': 'planned'}, format='json').status_code == 400
    assert api.delete(task_url).status_code == 400
    assert api.post('/api/v1/study-tasks', {'plan': plan['id'], 'title': 'Late new task', 'scheduled_on': plan['starts_on']}, format='json').status_code == 400
    assert api.patch(url, {'status': 'active'}, format='json').status_code == 200
    assert api.patch(task_url, {'status': 'planned'}, format='json').status_code == 200


def test_stale_edits_do_not_overwrite_plan_or_task(planner):
    api = planner['api']
    for resource, record in [('study-plans', planner['plan']), ('study-tasks', planner['task'])]:
        url = f"/api/v1/{resource}/{record['id']}"
        body = {'title': 'Latest title', 'expected_updated_at': record['updated_at']}
        assert api.patch(url, body, format='json').status_code == 200
        assert api.patch(url, {**body, 'title': 'Stale title'}, format='json').status_code == 409
        assert api.get(url).json()['data']['title'] == 'Latest title'


def test_dates_exam_date_and_task_duration_bounds(planner):
    api, plan, task = planner['api'], planner['plan'], planner['task']
    url = '/api/v1/study-plans/' + plan['id']
    assert api.patch(url, {'exam_date': (planner['start'] - timedelta(days=1)).isoformat()}, format='json').status_code == 400
    assert api.patch(url, {'starts_on': (planner['start'] + timedelta(days=1)).isoformat()}, format='json').status_code == 400
    task_url = '/api/v1/study-tasks/' + task['id']
    for minutes in [0, 1441]:
        assert api.patch(task_url, {'estimated_minutes': minutes}, format='json').status_code == 400
    assert api.patch(task_url, {'scheduled_on': (planner['start'] - timedelta(days=1)).isoformat()}, format='json').status_code == 400


def test_other_users_cannot_attach_edit_or_delete_planner_records(planner):
    other = client(planner['author'])
    plan, task = planner['plan'], planner['task']
    for resource, record in [('study-plans', plan), ('study-tasks', task)]:
        url = f"/api/v1/{resource}/{record['id']}"
        assert other.get(url).status_code == 404
        assert other.patch(url, {'title': 'Access denied'}, format='json').status_code == 404
        assert other.delete(url).status_code == 404
    assert other.post('/api/v1/study-tasks', {'plan': plan['id'], 'title': 'Other task', 'scheduled_on': plan['starts_on']}, format='json').status_code == 400
    assert planner['api'].patch('/api/v1/study-plans/' + plan['id'], {'owner': str(planner['author'].pk)}, format='json').status_code == 200
    assert StudyPlan.objects.get(pk=plan['id']).owner == planner['student']


def test_deleting_a_plan_removes_only_its_tasks(planner):
    api = planner['api']
    assert api.delete('/api/v1/study-plans/' + planner['plan']['id']).status_code == 204
    assert not StudyTask.objects.filter(pk=planner['task']['id']).exists()
    assert api.get('/api/v1/study-tasks/' + planner['task']['id']).status_code == 404
