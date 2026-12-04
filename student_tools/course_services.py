"""Course availability and completion use the same reviewed lesson set everywhere."""
from django.db import connection
from django.db.models import Count, F, Q
from decimal import Decimal
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from knowledge.models import visible_topic_ids
from .models import Course, CourseEnrollment, CourseLesson


def available_lessons(course=None):
    rows = CourseLesson.objects.filter(
        is_active=True, content_version__status='published',
        content_version__content__is_active=True,
        content_version_id=F('content_version__content__active_version_id'),
        content_version__content__topic_id__in=visible_topic_ids(),
        content_version__content__topic__subject_id=F('course__subject_id'),
    )
    return rows.filter(course=course) if course else rows


def completion(enrollment):
    if hasattr(enrollment, '_available_lesson_count'):
        return enrollment._available_lesson_count, enrollment._completed_lesson_count
    available = available_lessons(enrollment.course)
    total = available.count()
    done = enrollment.lesson_progress.filter(completed=True, lesson__in=available).count()
    return total, done


def enrollments_with_counts(queryset):
    available = available_lessons()
    return queryset.annotate(
        _available_lesson_count=Count('course__lessons', filter=Q(course__lessons__in=available), distinct=True),
        _completed_lesson_count=Count('lesson_progress', filter=Q(lesson_progress__completed=True, lesson_progress__lesson__in=available), distinct=True),
    )


def reconcile(enrollment):
    total, done = completion(enrollment)
    status = CourseEnrollment.Status.COMPLETED if total and done == total else CourseEnrollment.Status.ACTIVE
    if enrollment.status != status:
        enrollment.status = status
        enrollment.completed_at = timezone.now() if status == CourseEnrollment.Status.COMPLETED else None
        enrollment.save(update_fields=['status', 'completed_at', 'updated_at'])
    return total, done


def blocked_courses(user, course, learning_state=None):
    blocked = []
    if learning_state is None:
        enrollments = enrollments_with_counts(CourseEnrollment.objects.filter(owner=user, course__in=course.prerequisites.all()))
        learning_state = {row.course_id: completion(row) for row in enrollments}
    for required in course.prerequisites.all():
        total, done = learning_state.get(required.pk, (0, 0))
        if not total or done != total:
            blocked.append({'id': str(required.pk), 'title': required.title})
    return blocked


def lesson_blockers(enrollment, lesson, available_ids=None, completed_ids=None):
    required = {row.pk for row in lesson.prerequisites.all()}
    if enrollment.course.sequential:
        order = available_ids if available_ids is not None else list(available_lessons(enrollment.course).values_list('pk', flat=True))
        required.update(order[:order.index(lesson.pk)])
    completed = completed_ids if completed_ids is not None else set(enrollment.lesson_progress.filter(completed=True, lesson_id__in=required).values_list('lesson_id', flat=True))
    return sorted(str(pk) for pk in required - completed)


def ensure_completion_allowed(enrollment, lesson):
    blockers = lesson_blockers(enrollment, lesson)
    if blockers:
        raise ValidationError({'lesson': 'Complete prerequisite lessons first.', 'prerequisites': blockers})
    if lesson.assessment_id:
        from assessments.models import Attempt
        attempts = Attempt.objects.filter(owner=enrollment.owner, assessment_id=lesson.assessment_id, state='submitted')
        # Scores are immutable server-side assessment results, never client reported.
        if not any(Decimal(str(row.result.get('total_marks', 0))) > 0 and Decimal(str(row.result.get('score', 0))) * 100 >= Decimal(str(row.result['total_marks'])) * lesson.pass_percent for row in attempts):
            raise ValidationError({'assessment': 'Submit the lesson assessment and meet its passing score first.'})


def validate_acyclic(instance, prerequisites, field):
    if not instance:
        return
    pending = list(prerequisites)
    visited = set()
    while pending:
        node = pending.pop()
        if node.pk == instance.pk:
            raise ValidationError({field: 'Prerequisites cannot contain a cycle.'})
        if node.pk not in visited:
            visited.add(node.pk)
            pending.extend(node.prerequisites.all())


def lock_catalog():
    # Serialize graph edits (including an empty catalogue) without blocking learners
    # on unrelated courses. This project uses PostgreSQL exclusively.
    with connection.cursor() as cursor:
        cursor.execute('SELECT pg_advisory_xact_lock(%s, %s)', [73142, 1])


def sync_class_calendar(live_class, owner=None):
    from .models import AcademicEvent
    owners = CourseEnrollment.objects.filter(course=live_class.course).values_list('owner_id', flat=True)
    if owner:
        owners = owners.filter(owner=owner)
    for owner_id in owners:
        values = {
            'subject_id': live_class.course.subject_id, 'title': live_class.title,
            'description': ('Cancelled. ' if live_class.cancelled else '') + live_class.description,
            'kind': 'study_session', 'starts_at': live_class.starts_at, 'ends_at': live_class.ends_at,
            'completed': live_class.cancelled or live_class.course.status != 'published',
        }
        event, created = AcademicEvent.objects.get_or_create(owner_id=owner_id, course_class=live_class, defaults=values)
        if not created:
            changed = [key for key, value in values.items() if getattr(event, key) != value]
            if changed:
                for key in changed:
                    setattr(event, key, values[key])
                event.save(update_fields=changed + ['updated_at'])
