from django.db import transaction
from django.db.models import Avg, Count, Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from drf_spectacular.utils import extend_schema, OpenApiParameter
from rest_framework import filters, serializers, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response

from common.permissions import IsContentReviewer
from reporting.services import audit
from .models import Course, CourseEnrollment, CourseLesson, CourseModule, CourseLiveClass, CourseFeedback
from .serializers import (
    CourseSerializer, CourseAdminSerializer, CourseLessonSerializer,
    CourseLessonAdminSerializer, CourseEnrollmentSerializer, CourseModuleSerializer,
    CourseLiveClassSerializer, CourseFeedbackSerializer, LessonProgressUpdateSerializer,
    LessonProgressSerializer,
    CourseRecommendationsSerializer, CourseProgressSerializer, CourseProgressResultSerializer,
    CourseAnalyticsSerializer, CourseAssessmentOptionSerializer,
)
from .course_services import (
    available_lessons, blocked_courses, completion, reconcile, lock_catalog,
    lesson_blockers, ensure_completion_allowed,
    sync_class_calendar,
    enrollments_with_counts,
)


@extend_schema(parameters=[OpenApiParameter('category', str), OpenApiParameter('subject', type=str)])
class CourseViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = CourseSerializer
    filter_backends = [filters.SearchFilter]
    search_fields = ['title', 'description', 'subject__name', 'category']

    def get_queryset(self):
        rows = Course.objects.filter(status='published', subject__is_active=True).select_related('subject').prefetch_related('prerequisites').annotate(
            lessons_count=Count('lessons', filter=Q(lessons__in=available_lessons()))
        ).filter(lessons_count__gt=0)
        rows = rows.order_by('subject__position', 'title', 'id')
        if 'subject' in self.request.query_params:
            rows = rows.filter(subject_id=serializers.UUIDField().run_validation(self.request.query_params['subject']))
        if 'category' in self.request.query_params:
            rows = rows.filter(category=serializers.CharField(max_length=100).run_validation(self.request.query_params['category']))
        return rows

    @extend_schema(responses=CourseLessonSerializer(many=True))
    @action(detail=True, methods=['get'])
    def lessons(self, request, pk=None):
        return Response(CourseLessonSerializer(available_lessons(self.get_object()).select_related('content_version__content__topic__parent', 'module'), many=True).data)

    @extend_schema(responses=CourseModuleSerializer(many=True))
    @action(detail=True, methods=['get'])
    def modules(self, request, pk=None):
        return Response(CourseModuleSerializer(self.get_object().modules.all(), many=True).data)

    @extend_schema(responses={200: {'type': 'array', 'items': {'type': 'string'}}})
    @action(detail=False, methods=['get'])
    def categories(self, request):
        return Response(list(self.get_queryset().exclude(category='').order_by('category').values_list('category', flat=True).distinct()))

    @extend_schema(responses=CourseRecommendationsSerializer)
    @action(detail=False, methods=['get'])
    def recommendations(self, request):
        from reporting.analytics import progress
        weak = {row['topic_id'] for row in progress(request.user)['weak_topics']}
        courses = list(self.get_queryset()[:100])
        relevant = {course.pk for course in courses}
        relevant.update(required.pk for course in courses for required in course.prerequisites.all())
        enrollments = {row.course_id: row for row in enrollments_with_counts(CourseEnrollment.objects.filter(owner=request.user, course_id__in=relevant))}
        learning_state = {key: completion(row) for key, row in enrollments.items()}
        from collections import defaultdict
        course_topics = defaultdict(set)
        for course_id, topic_id in available_lessons().filter(course_id__in=relevant).values_list('course_id', 'content_version__content__topic_id'):
            course_topics[course_id].add(str(topic_id))
        candidates = []
        # Bound personalization work; catalogue pagination remains available for all courses.
        for course in courses:
            enrollment = enrollments.get(course.pk)
            total, done = completion(enrollment) if enrollment else (course.lessons_count, 0)
            if total and done == total or blocked_courses(request.user, course, learning_state):
                continue
            reasons, score = [], 0
            if enrollment:
                reasons.append('Continue your enrolled course'); score += 10
            topics = course_topics[course.pk]
            if topics.intersection(str(value) for value in weak):
                reasons.append('Practise topics needing improvement in scored work'); score += 5
            if not reasons:
                reasons.append('Available course with prerequisites satisfied')
            candidates.append((score, str(course.pk), {'course': CourseSerializer(course).data, 'reasons': reasons}))
        candidates.sort(key=lambda row: (-row[0], row[1]))
        return Response({'method': 'progress_and_scored_evidence', 'results': [row[2] for row in candidates[:10]]})


class CatalogMutationMixin:
    permission_classes = [IsContentReviewer]
    http_method_names = ['get', 'post', 'patch', 'delete', 'head', 'options']

    def _lock_target(self):
        if self.kwargs.get('pk'):
            instance = self.get_object()
            course_id = instance.pk if isinstance(instance, Course) else instance.course_id
        elif self.serializer_class is CourseAdminSerializer:
            return
        else:
            course_id = serializers.UUIDField().run_validation(self.request.data.get('course'))
        get_object_or_404(Course.objects.select_for_update(of=('self',)), pk=course_id)

    @transaction.atomic
    def create(self, request, *args, **kwargs):
        lock_catalog()
        self._lock_target()
        return super().create(request, *args, **kwargs)

    @transaction.atomic
    def update(self, request, *args, **kwargs):
        lock_catalog()
        self._lock_target()
        return super().update(request, *args, **kwargs)

    @transaction.atomic
    def destroy(self, request, *args, **kwargs):
        lock_catalog()
        self._lock_target()
        return super().destroy(request, *args, **kwargs)


class CourseAdminViewSet(CatalogMutationMixin, viewsets.ModelViewSet):
    serializer_class = CourseAdminSerializer
    queryset = Course.objects.select_related('subject', 'created_by').prefetch_related('prerequisites')

    @extend_schema(responses=CourseAssessmentOptionSerializer(many=True))
    @action(detail=False, methods=['get'], url_path='assessment-options')
    def assessment_options(self, request):
        from assessments.models import Assessment
        return Response(list(Assessment.objects.filter(published=True, generated=False).values('id', 'title')))

    def perform_create(self, serializer):
        course = serializer.save(created_by=self.request.user)
        audit(self.request.user, 'course.create', course)

    def perform_update(self, serializer):
        was_published = serializer.instance.status == 'published'
        course = serializer.save()
        if course.status == 'published' and not was_published:
            course.published_at = timezone.now()
            course.save(update_fields=['published_at', 'updated_at'])
        audit(self.request.user, 'course.update', course)
        for live_class in course.live_classes.filter(ends_at__gte=timezone.now()):
            sync_class_calendar(live_class)

    def perform_destroy(self, instance):
        if instance.unlocks.exclude(status='archived').exists():
            raise ValidationError('Remove this course from dependent course prerequisites before archiving.')
        instance.status = 'archived'
        instance.save(update_fields=['status', 'updated_at'])
        audit(self.request.user, 'course.archive', instance)
        instance.live_classes.filter(ends_at__gte=timezone.now()).update(cancelled=True)
        from .models import AcademicEvent
        AcademicEvent.objects.filter(course_class__course=instance).update(completed=True)

    @extend_schema(responses=CourseAnalyticsSerializer)
    @action(detail=True, methods=['get'])
    def analytics(self, request, pk=None):
        course = self.get_object()
        available = available_lessons(course)
        total_lessons = available.count()
        enrollments = course.enrollments.annotate(done=Count('lesson_progress', filter=Q(lesson_progress__completed=True, lesson_progress__lesson__in=available)))
        total = enrollments.count()
        completed = enrollments.filter(done=total_lessons).count() if total_lessons else 0
        feedback = CourseFeedback.objects.filter(enrollment__course=course)
        lessons = []
        lesson_rows = list(available.annotate(completed_students=Count('student_progress', filter=Q(student_progress__completed=True))))
        for lesson in lesson_rows:
            lessons.append({'lesson': str(lesson.pk), 'title': lesson.title, 'completed_students': lesson.completed_students})
        outcomes = []
        for outcome in course.outcomes:
            required = [lesson.pk for lesson in lesson_rows if outcome in lesson.outcomes]
            achieved = course.enrollments.annotate(matched=Count('lesson_progress', filter=Q(lesson_progress__completed=True, lesson_progress__lesson_id__in=required))).filter(matched=len(required)).count() if required else 0
            outcomes.append({'outcome': outcome, 'required_lessons': len(required), 'completed_students': achieved,
                             'completion_percent': round(achieved * 100 / total) if total else 0, 'coverage_status': 'mapped' if required else 'unmapped'})
        return Response({'enrollments': total, 'completed': completed, 'completion_percent': round(completed * 100 / total) if total else 0,
                         'feedback_count': feedback.count(), 'average_rating': feedback.aggregate(value=Avg('rating'))['value'],
                         'outcomes': course.outcomes, 'outcome_progress': outcomes, 'outcome_measurement': 'Lesson completion and linked assessment pass requirements; not proof of mastery.', 'lessons': lessons})

    @extend_schema(responses=CourseFeedbackSerializer(many=True))
    @action(detail=True, methods=['get'])
    def feedback(self, request, pk=None):
        rows = CourseFeedback.objects.filter(enrollment__course=self.get_object())
        page = self.paginate_queryset(rows)
        return self.get_paginated_response(CourseFeedbackSerializer(page, many=True).data)


class CourseLessonAdminViewSet(CatalogMutationMixin, viewsets.ModelViewSet):
    serializer_class = CourseLessonAdminSerializer
    queryset = CourseLesson.objects.select_related('course', 'content_version__content__topic', 'module', 'assessment').prefetch_related('prerequisites')

    def get_queryset(self):
        rows = super().get_queryset()
        if 'course' in self.request.query_params:
            rows = rows.filter(course_id=serializers.UUIDField().run_validation(self.request.query_params['course']))
        return rows

    def perform_create(self, serializer):
        if serializer.validated_data['course'].lessons.count() >= 500:
            raise ValidationError('A course supports at most 500 lessons.')
        lesson = serializer.save()
        audit(self.request.user, 'course_lesson.create', lesson)

    def perform_update(self, serializer):
        if serializer.validated_data.get('is_active') is False and serializer.instance.unlocks.filter(is_active=True).exists():
            raise ValidationError('Remove dependent lesson prerequisites before deactivating this lesson.')
        lesson = serializer.save()
        audit(self.request.user, 'course_lesson.update', lesson)

    def perform_destroy(self, instance):
        if instance.unlocks.filter(is_active=True).exists():
            raise ValidationError('Remove dependent lesson prerequisites before deactivating this lesson.')
        instance.is_active = False
        instance.save(update_fields=['is_active', 'updated_at'])
        audit(self.request.user, 'course_lesson.archive', instance)


class CourseModuleAdminViewSet(CatalogMutationMixin, viewsets.ModelViewSet):
    serializer_class = CourseModuleSerializer
    queryset = CourseModule.objects.select_related('course')

    def get_queryset(self):
        rows = super().get_queryset()
        if 'course' in self.request.query_params:
            rows = rows.filter(course_id=serializers.UUIDField().run_validation(self.request.query_params['course']))
        return rows

    def perform_create(self, serializer):
        if serializer.validated_data['course'].modules.count() >= 100:
            raise ValidationError('A course supports at most 100 modules.')
        audit(self.request.user, 'course_module.create', serializer.save())

    def perform_update(self, serializer):
        audit(self.request.user, 'course_module.update', serializer.save())

    def perform_destroy(self, instance):
        if instance.lessons.exists():
            raise ValidationError('Move lessons out of this module before deleting it.')
        audit(self.request.user, 'course_module.delete', instance)
        instance.delete()


class CourseLiveClassAdminViewSet(CourseModuleAdminViewSet):
    serializer_class = CourseLiveClassSerializer
    queryset = CourseLiveClass.objects.select_related('course')

    def perform_create(self, serializer):
        live_class = serializer.save()
        sync_class_calendar(live_class)
        audit(self.request.user, 'course_class.create', live_class)

    def perform_update(self, serializer):
        live_class = serializer.save()
        sync_class_calendar(live_class)
        audit(self.request.user, 'course_class.update', live_class)

    def perform_destroy(self, instance):
        instance.cancelled = True
        instance.save(update_fields=['cancelled', 'updated_at'])
        sync_class_calendar(instance)
        audit(self.request.user, 'course_class.cancel', instance)


class CourseEnrollmentViewSet(viewsets.ModelViewSet):
    serializer_class = CourseEnrollmentSerializer
    queryset = CourseEnrollment.objects.none()
    http_method_names = ['get', 'post', 'head', 'options']

    def get_queryset(self):
        rows = enrollments_with_counts(CourseEnrollment.objects.filter(owner=self.request.user).select_related('course__subject'))
        if 'course' in self.request.query_params:
            rows = rows.filter(course_id=serializers.UUIDField().run_validation(self.request.query_params['course']))
        return rows

    @transaction.atomic
    def create(self, request, *args, **kwargs):
        course_id = serializers.UUIDField().run_validation(request.data.get('course'))
        get_object_or_404(Course.objects.select_for_update(of=('self',)), pk=course_id)
        return super().create(request, *args, **kwargs)

    def perform_create(self, serializer):
        enrollment = serializer.save()
        for live_class in enrollment.course.live_classes.filter(ends_at__gte=timezone.now()):
            sync_class_calendar(live_class, owner=self.request.user)
        audit(self.request.user, 'course.enroll', enrollment)

    def _enrollment(self):
        enrollment = self.get_object()
        if enrollment.course.status != 'published' or not enrollment.course.subject.is_active:
            raise ValidationError('This course is currently unavailable. Your learning history is retained.')
        return enrollment

    @extend_schema(methods=['GET'], responses=CourseProgressSerializer)
    @extend_schema(methods=['POST'], request=LessonProgressUpdateSerializer, responses=CourseProgressResultSerializer)
    @action(detail=True, methods=['get', 'post'], serializer_class=LessonProgressUpdateSerializer)
    @transaction.atomic
    def progress(self, request, pk=None):
        enrollment = self._enrollment()
        get_object_or_404(Course.objects.select_for_update(of=('self',)), pk=enrollment.course_id)
        enrollment = CourseEnrollment.objects.select_for_update(of=('self',)).select_related('course__subject').get(pk=enrollment.pk)
        if enrollment.course.status != 'published' or not enrollment.course.subject.is_active:
            raise ValidationError('This course is currently unavailable. Your learning history is retained.')
        active = available_lessons(enrollment.course).select_related('content_version__content__topic__parent', 'module', 'assessment').prefetch_related('prerequisites')
        total, done = reconcile(enrollment)
        if request.method == 'GET':
            saved = {row.lesson_id: row for row in enrollment.lesson_progress.all()}
            available_ids = [lesson.pk for lesson in active]
            completed_ids = {row.lesson_id for row in saved.values() if row.completed}
            lessons = []
            for lesson in active:
                progress = saved.get(lesson.pk)
                item = CourseLessonSerializer(lesson).data
                item.update(completed=progress.completed if progress else False, bookmarked=progress.bookmarked if progress else False,
                            completed_at=progress.completed_at if progress else None, blocked_by=lesson_blockers(enrollment, lesson, available_ids, completed_ids))
                lessons.append(item)
            eligible = [row for row in lessons if not row['completed'] and not row['blocked_by']]
            reason = 'Next available lesson in course order'
            if eligible and not enrollment.course.sequential:
                from reporting.analytics import progress
                weak = {str(row['topic_id']) for row in progress(request.user)['weak_topics']}
                prioritized = [row for row in eligible if str(row['topic']) in weak]
                if prioritized:
                    eligible = prioritized
                    reason = 'Review a topic needing improvement in scored work'
            return Response({'enrollment': str(enrollment.pk), 'status': enrollment.status, 'completed_lessons': done,
                             'total_lessons': total, 'progress_percent': round(done * 100 / total) if total else 0,
                             'next_lesson': eligible[0]['id'] if eligible else None, 'recommendation_reason': reason if eligible else None, 'lessons': lessons})
        data = LessonProgressUpdateSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        lesson = get_object_or_404(active, pk=data.validated_data['lesson'])
        if data.validated_data.get('completed'):
            ensure_completion_allowed(enrollment, lesson)
        elif data.validated_data.get('completed') is False:
            # Do not leave dependent lessons completed after undoing a prerequisite.
            completed_ids = set(enrollment.lesson_progress.filter(completed=True).values_list('lesson_id', flat=True))
            if lesson.unlocks.filter(pk__in=completed_ids).exists() or (enrollment.course.sequential and any(row.pk in completed_ids for row in list(active)[list(active).index(lesson)+1:])):
                raise ValidationError('Undo completed dependent lessons first.')
        progress, _ = enrollment.lesson_progress.get_or_create(lesson=lesson)
        if 'completed' in data.validated_data:
            completed = data.validated_data['completed']
            if completed != progress.completed:
                progress.completed_at = timezone.now() if completed else None
            progress.completed = completed
        if 'bookmarked' in data.validated_data:
            progress.bookmarked = data.validated_data['bookmarked']
        progress.save()
        reconcile(enrollment)
        audit(request.user, 'course_lesson.progress', progress, {'completed': progress.completed, 'bookmarked': progress.bookmarked})
        return Response({'progress': LessonProgressSerializer(progress).data, 'enrollment': CourseEnrollmentSerializer(enrollment, context=self.get_serializer_context()).data})

    @extend_schema(request=CourseFeedbackSerializer, responses=CourseFeedbackSerializer)
    @action(detail=True, methods=['get', 'post'])
    @transaction.atomic
    def feedback(self, request, pk=None):
        enrollment = self.get_object()
        enrollment = CourseEnrollment.objects.select_for_update().get(pk=enrollment.pk)
        existing = CourseFeedback.objects.filter(enrollment=enrollment).first()
        if request.method == 'GET':
            return Response(CourseFeedbackSerializer(existing).data if existing else None)
        if not enrollment.lesson_progress.filter(completed=True).exists():
            raise ValidationError('Complete at least one lesson before reviewing this course.')
        data = CourseFeedbackSerializer(existing, data=request.data)
        data.is_valid(raise_exception=True)
        feedback = data.save(enrollment=enrollment)
        audit(request.user, 'course.feedback', feedback)
        return Response(CourseFeedbackSerializer(feedback).data)

    @extend_schema(responses=CourseLiveClassSerializer(many=True))
    @action(detail=True, methods=['get'], url_path='live-classes')
    def live_classes(self, request, pk=None):
        enrollment = self._enrollment()
        return Response(CourseLiveClassSerializer(enrollment.course.live_classes.filter(ends_at__gte=timezone.now()), many=True).data)
