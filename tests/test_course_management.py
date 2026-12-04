from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
import uuid

import pytest
from django.db import close_old_connections
from django.utils import timezone
from rest_framework.test import APIClient

from assessments.models import Assessment, Attempt
from student_tools.models import Course, CourseLesson, CourseEnrollment, CourseFeedback, AcademicEvent

pytestmark = pytest.mark.django_db


def client(user):
    api = APIClient()
    api.force_authenticate(user)
    return api


@pytest.fixture
def curriculum(phase2):
    course = Course.objects.create(subject=phase2['subject'], created_by=phase2['author'], title='Reviewed AI course', slug='reviewed-ai', category='Computing', outcomes=['Understand vectors'], status='published', published_at=timezone.now())
    first = CourseLesson.objects.create(course=course, content_version=phase2['version'], title='First lesson', position=1)
    second = CourseLesson.objects.create(course=course, content_version=phase2['version'], title='Second lesson', position=2)
    student, reviewer = client(phase2['student']), client(phase2['reviewer'])
    enrolled = student.post('/api/v1/course-enrollments', {'course': str(course.pk)}, format='json')
    assert enrolled.status_code == 201, enrolled.data
    enrollment = CourseEnrollment.objects.get(pk=enrolled.data['id'])
    return phase2, course, first, second, student, reviewer, enrollment


def update(api, enrollment, lesson, **kwargs):
    return api.post(f'/api/v1/course-enrollments/{enrollment.pk}/progress', {'lesson': str(lesson.pk), **kwargs}, format='json')


def test_catalogue_modules_resources_and_reviewer_permissions(curriculum):
    data, course, first, second, student, reviewer, enrollment = curriculum
    module = reviewer.post('/api/v1/admin/course-modules', {'course': str(course.pk), 'title': 'Module one', 'position': 1}, format='json')
    assert module.status_code == 201, module.data
    resource = {'kind': 'pdf', 'title': 'Licensed PDF', 'url': 'https://example.org/lesson.pdf', 'license': 'CC BY 4.0', 'attribution': 'Author'}
    changed = reviewer.patch(f'/api/v1/admin/course-lessons/{first.pk}', {'module': module.data['id'], 'resources': [resource]}, format='json')
    assert changed.status_code == 200, changed.data
    assert student.get(f'/api/v1/courses/{course.pk}/modules').data[0]['title'] == 'Module one'
    lesson = student.get(f'/api/v1/courses/{course.pk}/lessons').data[0]
    assert lesson['resources'] == [resource]
    assert 'formulas' in lesson['content'] and 'review_note' not in lesson['content']
    assert student.get('/api/v1/courses?category=Computing').data['count'] == 1
    assert student.get('/api/v1/courses/categories').data == ['Computing']
    assert student.get('/api/v1/admin/course-modules').status_code == 403
    assert student.get('/api/v1/admin/course-live-classes').status_code == 403
    assert student.get('/api/v1/courses?subject=bad').status_code == 400
    assert reviewer.delete(f"/api/v1/admin/course-modules/{module.data['id']}").status_code == 400
    for bad in [{**resource, 'url': 'javascript:alert(1)'}, {**resource, 'url': 'https://127.0.0.1/a'}, {**resource, 'url': 'https://user:password@example.org/a'}, {**resource, 'license': ''}, {**resource, 'kind': 'html'}]:
        response = reviewer.patch(f'/api/v1/admin/course-lessons/{first.pk}', {'resources': [bad]}, format='json')
        assert response.status_code == 400, response.data
    assert reviewer.patch(f'/api/v1/admin/course-lessons/{first.pk}', {'pass_percent': 101}, format='json').status_code == 400


def test_progress_is_idempotent_reopens_and_excludes_unavailable_material(curriculum):
    data, course, first, second, student, reviewer, enrollment = curriculum
    one = update(student, enrollment, first, completed=True, bookmarked=True)
    assert one.status_code == 200, one.data
    timestamp = one.data['progress']['completed_at']
    assert update(student, enrollment, first, completed=True).data['progress']['completed_at'] == timestamp
    assert update(student, enrollment, second, completed=True).data['enrollment']['status'] == 'completed'
    row = CourseLesson.objects.create(course=course, content_version=data['version'], title='New lesson', position=3)
    result = student.get(f'/api/v1/course-enrollments/{enrollment.pk}')
    assert result.data['status'] == 'active' and result.data['completed_at'] is None
    assert student.get(f'/api/v1/course-enrollments/{enrollment.pk}/progress').data['status'] == 'active'
    # Inactive lesson progress must not make available completion counts exceed 100%.
    second.is_active = False; second.save()
    result = update(student, enrollment, row, completed=True)
    assert result.data['enrollment']['progress_percent'] == 100
    assert result.data['enrollment']['status'] == 'completed'
    data['content'].is_active = False; data['content'].save()
    assert student.get('/api/v1/courses').data['count'] == 0
    assert student.get(f'/api/v1/course-enrollments/{enrollment.pk}/progress').data['total_lessons'] == 0
    assert student.get(f'/api/v1/course-enrollments/{enrollment.pk}').data['status'] == 'active'
    course.status = 'archived'; course.save()
    assert student.get(f'/api/v1/course-enrollments/{enrollment.pk}/progress').status_code == 400


def test_private_feedback_ownership_replacement_and_analytics(curriculum):
    data, course, first, second, student, reviewer, enrollment = curriculum
    path = f'/api/v1/course-enrollments/{enrollment.pk}/feedback'
    assert student.get(path).data is None
    assert student.post(path, {'rating': 5}, format='json').status_code == 400
    update(student, enrollment, first, completed=True)
    assert student.post(path, {'rating': 0}, format='json').status_code == 400
    result = student.post(path, {'rating': 4, 'comment': 'Useful'}, format='json')
    assert result.status_code == 200, result.data
    pk = result.data['id']
    assert student.post(path, {'rating': 5, 'comment': 'Updated'}, format='json').data['id'] == pk
    assert CourseFeedback.objects.count() == 1
    assert client(data['author']).get(path).status_code == 404
    assert client(data['author']).post(path, {'rating': 1}, format='json').status_code == 404
    stats = reviewer.get(f'/api/v1/admin/courses/{course.pk}/analytics')
    assert stats.status_code == 200, stats.data
    assert stats.data['average_rating'] == 5 and stats.data['enrollments'] == 1
    assert reviewer.get(f'/api/v1/admin/courses/{course.pk}/feedback').data['count'] == 1
    assert student.get(f'/api/v1/admin/courses/{course.pk}/feedback').status_code == 403


def test_course_prerequisites_cycles_and_enrollment_gate(curriculum):
    data, course, first, second, student, reviewer, enrollment = curriculum
    dependent = Course.objects.create(subject=data['subject'], created_by=data['author'], title='Advanced', slug='advanced', status='published')
    CourseLesson.objects.create(course=dependent, content_version=data['version'], title='Advanced lesson')
    response = reviewer.patch(f'/api/v1/admin/courses/{dependent.pk}', {'prerequisites': [str(course.pk)]}, format='json')
    assert response.status_code == 200, response.data
    assert student.post('/api/v1/course-enrollments', {'course': str(dependent.pk)}, format='json').status_code == 400
    # Existing enrollments freeze prerequisites; a cycle is also disallowed for new courses.
    assert reviewer.patch(f'/api/v1/admin/courses/{course.pk}', {'prerequisites': [str(dependent.pk)]}, format='json').status_code == 400
    assert reviewer.delete(f'/api/v1/admin/courses/{course.pk}').status_code == 400
    assert reviewer.patch(f'/api/v1/admin/courses/{course.pk}', {'status': 'archived'}, format='json').status_code == 400
    update(student, enrollment, first, completed=True); update(student, enrollment, second, completed=True)
    result = student.post('/api/v1/course-enrollments', {'course': str(dependent.pk)}, format='json')
    assert result.status_code == 201, result.data
    assert student.post('/api/v1/course-enrollments', {'course': str(dependent.pk)}, format='json').data['id'] == result.data['id']


def test_lesson_sequencing_undo_gate_and_immutable_material(curriculum):
    data, course, first, second, student, reviewer, enrollment = curriculum
    # Explicit dependency fixture; API freezes ordering after first enrollment.
    second.prerequisites.add(first)
    assert update(student, enrollment, second, completed=True).status_code == 400
    progress = student.get(f'/api/v1/course-enrollments/{enrollment.pk}/progress').data
    assert progress['next_lesson'] == str(first.pk)
    assert str(first.pk) in progress['lessons'][1]['blocked_by']
    update(student, enrollment, first, completed=True)
    assert update(student, enrollment, second, completed=True).status_code == 200
    assert update(student, enrollment, first, completed=False).status_code == 400
    assert update(student, enrollment, second, completed=False).status_code == 200
    assert update(student, enrollment, first, completed=False).status_code == 200
    assert reviewer.delete(f'/api/v1/admin/course-lessons/{first.pk}').status_code == 400
    assert reviewer.patch(f'/api/v1/admin/course-lessons/{first.pk}', {'position': 9}, format='json').status_code == 400
    assert reviewer.patch(f'/api/v1/admin/course-lessons/{second.pk}', {'pass_percent': 10}, format='json').status_code == 400


def test_interactive_assessment_requires_owned_submitted_passing_score(curriculum):
    data, course, first, second, student, reviewer, enrollment = curriculum
    assessment = Assessment.objects.create(owner=data['author'], title='Reviewed quiz', kind='quiz', duration_seconds=300, published=True, questions=[{'id': str(uuid.uuid4()), 'topic_id': str(data['topic'].pk), 'kind': 'mcq'}])
    changed = reviewer.patch(f'/api/v1/admin/course-lessons/{first.pk}', {'assessment': str(assessment.pk), 'pass_percent': 60}, format='json')
    assert changed.status_code == 200, changed.data
    assert update(student, enrollment, first, completed=True).status_code == 400
    attempt = Attempt.objects.create(owner=data['author'], assessment=assessment, request_id=uuid.uuid4(), deadline=timezone.now(), submitted_at=timezone.now(), state='submitted', questions=[], result={'score': '9', 'total_marks': '10'})
    assert update(student, enrollment, first, completed=True).status_code == 400
    attempt.owner = data['student']; attempt.result = {'score': '5', 'total_marks': '10'}; attempt.save()
    assert update(student, enrollment, first, completed=True).status_code == 400
    attempt.result = {'score': '6', 'total_marks': '10'}; attempt.save()
    assert update(student, enrollment, first, completed=True).status_code == 200
    assert reviewer.patch(f'/api/v1/admin/course-lessons/{first.pk}', {'assessment': None, 'pass_percent': 0}, format='json').status_code == 400
    assert reviewer.get('/api/v1/admin/courses/assessment-options').data == [{'id': assessment.pk, 'title': 'Reviewed quiz'}]


def test_live_class_calendar_sync_cancellation_and_private_links(curriculum):
    data, course, first, second, student, reviewer, enrollment = curriculum
    now = timezone.now()
    payload = {'course': str(course.pk), 'title': 'Live lesson', 'starts_at': (now + timedelta(hours=2)).isoformat(), 'ends_at': (now + timedelta(hours=3)).isoformat(), 'meeting_url': 'https://meet.example.org/course'}
    result = reviewer.post('/api/v1/admin/course-live-classes', payload, format='json')
    assert result.status_code == 201, result.data
    class_id = result.data['id']
    event = AcademicEvent.objects.get(owner=data['student'], course_class_id=class_id)
    assert event.kind == 'study_session'
    assert student.patch(f'/api/v1/calendar-events/{event.pk}', {'title': 'Tamper'}, format='json').status_code == 400
    assert student.delete(f'/api/v1/calendar-events/{event.pk}').status_code == 400
    assert student.get(f'/api/v1/course-enrollments/{enrollment.pk}/live-classes').data[0]['meeting_url'] == payload['meeting_url']
    assert client(data['author']).get(f'/api/v1/course-enrollments/{enrollment.pk}/live-classes').status_code == 404
    assert student.get(f'/api/v1/courses/{course.pk}').data.get('meeting_url') is None
    other = client(data['author']).post('/api/v1/course-enrollments', {'course': str(course.pk)}, format='json')
    assert other.status_code == 201
    assert AcademicEvent.objects.filter(course_class_id=class_id).count() == 2
    assert reviewer.patch(f'/api/v1/admin/course-live-classes/{class_id}', {'ends_at': now.isoformat()}, format='json').status_code == 400
    assert reviewer.delete(f'/api/v1/admin/course-live-classes/{class_id}').status_code == 204
    event.refresh_from_db(); assert event.completed
    assert student.get(f'/api/v1/course-enrollments/{enrollment.pk}/live-classes').data[0]['cancelled']


def test_recommendations_and_progress_share_reviewed_visibility(curriculum):
    data, course, first, second, student, reviewer, enrollment = curriculum
    recommendations = student.get('/api/v1/courses/recommendations')
    assert recommendations.status_code == 200, recommendations.data
    assert recommendations.data['results'][0]['course']['id'] == str(course.pk)
    assert recommendations.data['results'][0]['reasons'] == ['Continue your enrolled course']
    data['content'].active_version = None; data['content'].save()
    assert student.get('/api/v1/courses/recommendations').data['results'] == []
    assert student.get('/api/v1/progress').data['learning']['courses'][0]['total_lessons'] == 0


def test_prerequisite_graph_cycles_rejected_before_enrollment(curriculum):
    data, course, first, second, student, reviewer, enrollment = curriculum
    enrollment.delete()
    assert reviewer.patch(f'/api/v1/admin/course-lessons/{second.pk}', {'prerequisites': [str(first.pk)]}, format='json').status_code == 200
    cycle = reviewer.patch(f'/api/v1/admin/course-lessons/{first.pk}', {'prerequisites': [str(second.pk)]}, format='json')
    assert cycle.status_code == 400 and 'cycle' in str(cycle.data)
    other = Course.objects.create(subject=data['subject'], created_by=data['author'], title='Other', slug='other', status='published')
    CourseLesson.objects.create(course=other, content_version=data['version'], title='Other lesson')
    assert reviewer.patch(f'/api/v1/admin/courses/{other.pk}', {'prerequisites': [str(course.pk)]}, format='json').status_code == 200
    cycle = reviewer.patch(f'/api/v1/admin/courses/{course.pk}', {'prerequisites': [str(other.pk)]}, format='json')
    assert cycle.status_code == 400 and 'cycle' in str(cycle.data)
    # Implicit sequential edges cannot conflict with explicit prerequisites.
    assert reviewer.patch(f'/api/v1/admin/courses/{course.pk}', {'sequential': True}, format='json').status_code == 200
    assert reviewer.patch(f'/api/v1/admin/course-lessons/{second.pk}', {'position': 0}, format='json').status_code == 400


def test_adaptive_next_lesson_uses_scored_evidence(curriculum, settings):
    from assessments.models import PracticeAnswer, Question
    from knowledge.models import ContentVersion, LearningContent, Topic
    settings.ANALYTICS_MINIMUM_ANSWERS = 3
    data, course, first, second, student, reviewer, enrollment = curriculum
    topic = Topic.objects.create(subject=data['subject'], name='Review topic', slug='review-topic')
    content = LearningContent.objects.create(topic=topic)
    version = ContentVersion.objects.create(content=content, number=1, title='Review concept', explanation='Reviewed explanation', author=data['author'], reviewer=data['reviewer'], status='published', published_at=timezone.now(), sources=data['version'].sources)
    content.active_version = version; content.save()
    second.content_version = version; second.save()
    question = Question.objects.create(topic=topic, author=data['author'], reviewer=data['reviewer'], kind='mcq', difficulty='beginner', text='Which vector?', options=['A', 'B'], correct_answer=0, explanation='A is correct.', status='published')
    for _ in range(3):
        PracticeAnswer.objects.create(owner=data['student'], question=question, topic=topic, request_id=uuid.uuid4(), answer=1, correct=False)
    progress = student.get(f'/api/v1/course-enrollments/{enrollment.pk}/progress')
    assert progress.status_code == 200, progress.data
    assert progress.data['next_lesson'] == str(second.pk)
    assert 'scored work' in progress.data['recommendation_reason']
    second.prerequisites.add(first)
    assert student.get(f'/api/v1/course-enrollments/{enrollment.pk}/progress').data['next_lesson'] == str(first.pk)


def test_large_course_progress_does_not_query_each_lesson(curriculum):
    from django.db import connection
    from django.test.utils import CaptureQueriesContext
    data, course, first, second, student, reviewer, enrollment = curriculum
    CourseLesson.objects.bulk_create([CourseLesson(course=course, content_version=data['version'], title=f'Lesson {index}', position=index + 3) for index in range(100)])
    with CaptureQueriesContext(connection) as captured:
        response = student.get(f'/api/v1/course-enrollments/{enrollment.pk}/progress')
    assert response.status_code == 200, response.data
    assert response.data['total_lessons'] == 102
    assert len(captured) < 60, f'Progress must use bulk queries, got {len(captured)} queries.'


def test_outcome_analytics_follow_mapped_lessons_without_claiming_mastery(curriculum):
    data, course, first, second, student, reviewer, enrollment = curriculum
    path = f'/api/v1/admin/course-lessons/{first.pk}'
    assert reviewer.patch(path, {'outcomes': ['Undeclared objective']}, format='json').status_code == 400
    assert reviewer.patch(path, {'outcomes': ['Understand vectors']}, format='json').status_code == 200
    assert reviewer.patch(f'/api/v1/admin/courses/{course.pk}', {'outcomes': []}, format='json').status_code == 400
    update(student, enrollment, first, completed=True)
    result = reviewer.get(f'/api/v1/admin/courses/{course.pk}/analytics')
    assert result.status_code == 200, result.data
    assert result.data['completed'] == 0
    assert result.data['outcome_progress'] == [{'outcome': 'Understand vectors', 'required_lessons': 1, 'completed_students': 1, 'completion_percent': 100, 'coverage_status': 'mapped'}]
    assert reviewer.patch(path, {'outcomes': []}, format='json').status_code == 400


@pytest.mark.django_db(transaction=True)
def test_concurrent_completion_preserves_both_updates(curriculum):
    data, course, first, second, student, reviewer, enrollment = curriculum
    def finish(lesson_id):
        close_old_connections()
        try:
            from accounts.models import User
            api = client(User.objects.get(pk=data['student'].pk))
            response = api.post(f'/api/v1/course-enrollments/{enrollment.pk}/progress', {'lesson': str(lesson_id), 'completed': True}, format='json')
            return response.status_code, response.data
        finally:
            close_old_connections()
    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(finish, [first.pk, second.pk]))
    assert all(code == 200 for code, _ in results), results
    enrollment.refresh_from_db()
    assert enrollment.status == 'completed'
    assert enrollment.lesson_progress.filter(completed=True).count() == 2
