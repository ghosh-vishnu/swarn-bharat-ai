from django.utils import timezone
from rest_framework import serializers
from drf_spectacular.utils import extend_schema_field

from knowledge.models import ContentVersion, visible_topic_ids

from .models import (
    AcademicEvent,
    Course,
    CourseEnrollment,
    CourseLesson,
    CourseModule,
    CourseFeedback,
    CourseLiveClass,
    Flashcard,
    FlashcardDeck,
    FlashcardReview,
    LessonProgress,
    StudyPlan,
    StudyTask,
)


class StudyPlanSerializer(serializers.ModelSerializer):
    tasks_count = serializers.IntegerField(read_only=True)
    completed_tasks = serializers.IntegerField(read_only=True)
    skipped_tasks = serializers.IntegerField(read_only=True)
    overdue_tasks = serializers.IntegerField(read_only=True)
    total_minutes = serializers.IntegerField(read_only=True)
    subject_name = serializers.CharField(source='subject.name', read_only=True, default='')
    expected_updated_at = serializers.DateTimeField(required=False, write_only=True)
    goal = serializers.CharField(max_length=12000, allow_blank=True, required=False)

    class Meta:
        model = StudyPlan
        exclude = ["owner"]
        read_only_fields = ["created_at", "updated_at", "tasks_count"]

    def validate(self, attrs):
        starts_on = attrs.get("starts_on", getattr(self.instance, "starts_on", None))
        ends_on = attrs.get("ends_on", getattr(self.instance, "ends_on", None))
        subject = attrs.get("subject", getattr(self.instance, "subject", None))
        if starts_on and ends_on and ends_on < starts_on:
            raise serializers.ValidationError(
                {"ends_on": "The end date must be on or after the start date."}
            )
        if (
            self.instance
            and starts_on
            and ends_on
            and self.instance.tasks.exclude(
                scheduled_on__range=(starts_on, ends_on)
            ).exists()
        ):
            raise serializers.ValidationError(
                {"ends_on": "Plan dates cannot exclude an already scheduled task."}
            )
        if subject and not subject.is_active:
            raise serializers.ValidationError({"subject": "Select an active subject."})
        exam_date = attrs.get('exam_date', getattr(self.instance, 'exam_date', None))
        if exam_date and starts_on and exam_date < starts_on:
            raise serializers.ValidationError({'exam_date': 'Exam date must not precede the plan start.'})
        if self.instance and subject and self.instance.tasks.filter(topic__isnull=False).exclude(topic__subject=subject).exists():
            raise serializers.ValidationError({'subject': 'Existing task topics belong to another subject.'})
        status = attrs.get('status', getattr(self.instance, 'status', 'active'))
        if status == 'completed' and self.instance and self.instance.tasks.filter(status='planned').exists():
            raise serializers.ValidationError({'status': 'Complete or skip all planned tasks first.'})
        return attrs


class StudyTaskSerializer(serializers.ModelSerializer):
    expected_updated_at = serializers.DateTimeField(required=False, write_only=True)
    description = serializers.CharField(max_length=12000, required=False, allow_blank=True)
    estimated_minutes = serializers.IntegerField(min_value=1, max_value=1440, required=False)
    topic_name = serializers.CharField(source='topic.name', read_only=True, default='')
    class Meta:
        model = StudyTask
        fields = '__all__'
        read_only_fields = ["created_at", "updated_at", 'completed_at']

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        request = self.context.get('request')
        self.fields['plan'].queryset = StudyPlan.objects.filter(owner=request.user) if request and request.user.is_authenticated else StudyPlan.objects.none()

    def validate(self, attrs):
        user = self.context["request"].user
        plan = attrs.get("plan", getattr(self.instance, "plan", None))
        topic = attrs.get("topic", getattr(self.instance, "topic", None))
        scheduled_on = attrs.get(
            "scheduled_on", getattr(self.instance, "scheduled_on", None)
        )
        if plan and plan.owner_id != user.pk:
            raise serializers.ValidationError({"plan": "Study plan unavailable."})
        if plan and (plan.status != 'active' or (self.instance and self.instance.plan.status != 'active')):
            raise serializers.ValidationError({'plan': 'Reopen the study plan before changing tasks.'})
        if topic:
            if topic.pk not in visible_topic_ids():
                raise serializers.ValidationError({"topic": "Topic unavailable."})
            if plan and plan.subject_id and topic.subject_id != plan.subject_id:
                raise serializers.ValidationError(
                    {"topic": "Topic must belong to the study plan subject."}
                )
        if plan and scheduled_on and not plan.starts_on <= scheduled_on <= plan.ends_on:
            raise serializers.ValidationError(
                {"scheduled_on": "Schedule the task within the study plan dates."}
            )
        return attrs

    def create(self, validated_data):
        if validated_data.get("status") == StudyTask.Status.COMPLETED:
            validated_data["completed_at"] = timezone.now()
        return super().create(validated_data)

    def update(self, instance, validated_data):
        status = validated_data.get("status", instance.status)
        if status == StudyTask.Status.COMPLETED and instance.status != status:
            validated_data["completed_at"] = timezone.now()
        elif status != StudyTask.Status.COMPLETED:
            validated_data["completed_at"] = None
        return super().update(instance, validated_data)


class StudyTaskFilterSerializer(serializers.Serializer):
    plan = serializers.UUIDField(required=False)
    scheduled_on = serializers.DateField(required=False)
    date_from = serializers.DateField(required=False)
    date_to = serializers.DateField(required=False)
    status = serializers.ChoiceField(choices=StudyTask.Status.choices, required=False)

    def validate(self, attrs):
        if attrs.get('date_from') and attrs.get('date_to') and attrs['date_from'] > attrs['date_to']:
            raise serializers.ValidationError({'date_to': 'The end date must not precede the start date.'})
        return attrs


class FlashcardDeckSerializer(serializers.ModelSerializer):
    cards_count = serializers.IntegerField(read_only=True)
    description = serializers.CharField(max_length=12000, allow_blank=True, required=False)

    class Meta:
        model = FlashcardDeck
        exclude = ["owner"]
        read_only_fields = ["created_at", "updated_at", "cards_count"]

    def validate(self, attrs):
        subject = attrs.get("subject", getattr(self.instance, "subject", None))
        topic = attrs.get("topic", getattr(self.instance, "topic", None))
        if subject and not subject.is_active:
            raise serializers.ValidationError({"subject": "Select an active subject."})
        if topic:
            if topic.pk not in visible_topic_ids():
                raise serializers.ValidationError({"topic": "Topic unavailable."})
            if subject and topic.subject_id != subject.pk:
                raise serializers.ValidationError(
                    {"topic": "Topic must belong to the selected subject."}
                )
        return attrs


class FlashcardSerializer(serializers.ModelSerializer):
    front = serializers.CharField(max_length=12000)
    back = serializers.CharField(max_length=12000)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        request = self.context.get('request')
        self.fields['deck'].queryset = FlashcardDeck.objects.filter(owner=request.user) if request and request.user.is_authenticated else FlashcardDeck.objects.none()
    class Meta:
        model = Flashcard
        fields = [
            "id",
            "deck",
            "front",
            "back",
            "position",
            "is_difficult",
            "last_reviewed_at",
            "created_at",
            "updated_at",
        ]
        read_only_fields = [
            "id",
            "is_difficult",
            "last_reviewed_at",
            "created_at",
            "updated_at",
        ]

    def validate(self, attrs):
        deck = attrs.get("deck", getattr(self.instance, "deck", None))
        if deck and deck.owner_id != self.context["request"].user.pk:
            raise serializers.ValidationError({"deck": "Flashcard deck unavailable."})
        for field in ("front", "back"):
            text = attrs.get(field, getattr(self.instance, field, ""))
            if not text.strip():
                raise serializers.ValidationError(
                    {field: "This field cannot be blank."}
                )
        return attrs


class FlashcardReviewSerializer(serializers.ModelSerializer):
    class Meta:
        model = FlashcardReview
        fields = ["id", "card", "outcome", "reviewed_at"]
        read_only_fields = ["id", "card", "reviewed_at"]


class ReviewOutcomeSerializer(serializers.Serializer):
    outcome = serializers.ChoiceField(choices=FlashcardReview.Outcome.choices)
    request_id = serializers.UUIDField(required=False)


class AcademicEventSerializer(serializers.ModelSerializer):
    class Meta:
        model = AcademicEvent
        exclude = ["owner"]
        read_only_fields = ["created_at", "updated_at", "course_class"]

    def validate(self, attrs):
        starts_at = attrs.get("starts_at", getattr(self.instance, "starts_at", None))
        ends_at = attrs.get("ends_at", getattr(self.instance, "ends_at", None))
        subject = attrs.get("subject", getattr(self.instance, "subject", None))
        topic = attrs.get("topic", getattr(self.instance, "topic", None))
        if starts_at and ends_at and ends_at <= starts_at:
            raise serializers.ValidationError(
                {"ends_at": "The end time must be after the start time."}
            )
        if subject and not subject.is_active:
            raise serializers.ValidationError({"subject": "Select an active subject."})
        if topic:
            if topic.pk not in visible_topic_ids():
                raise serializers.ValidationError({"topic": "Topic unavailable."})
            if subject and topic.subject_id != subject.pk:
                raise serializers.ValidationError(
                    {"topic": "Topic must belong to the selected subject."}
                )
        return attrs


class CourseAdminSerializer(serializers.ModelSerializer):
    outcomes = serializers.ListField(child=serializers.CharField(max_length=500), max_length=30, required=False)
    class Meta:
        model = Course
        exclude = ["created_by"]
        read_only_fields = ["id", "published_at", "created_at", "updated_at"]

    def validate(self, attrs):
        subject = attrs.get("subject", getattr(self.instance, "subject", None))
        status = attrs.get(
            "status", getattr(self.instance, "status", Course.Status.DRAFT)
        )
        if subject and not subject.is_active:
            raise serializers.ValidationError({"subject": "Select an active subject."})
        from .course_services import available_lessons, validate_acyclic
        if self.instance and subject.pk != self.instance.subject_id and (self.instance.lessons.exists() or self.instance.enrollments.exists()):
            raise serializers.ValidationError({'subject': 'A course with lessons or enrollments cannot change subject.'})
        if 'prerequisites' in attrs:
            if len(attrs['prerequisites']) > 50:
                raise serializers.ValidationError({'prerequisites': 'Select at most 50 prerequisite courses.'})
            validate_acyclic(self.instance, attrs['prerequisites'], 'prerequisites')
            if any(row.status != 'published' or not row.subject.is_active for row in attrs['prerequisites']):
                raise serializers.ValidationError({'prerequisites': 'Select published, available courses.'})
        if self.instance and self.instance.enrollments.exists():
            if 'sequential' in attrs and attrs['sequential'] != self.instance.sequential or 'prerequisites' in attrs and set(row.pk for row in attrs['prerequisites']) != set(self.instance.prerequisites.values_list('pk', flat=True)):
                raise serializers.ValidationError('Course sequencing and prerequisites cannot change after enrollment.')
        if self.instance and 'outcomes' in attrs:
            for lesson_outcomes in self.instance.lessons.values_list('outcomes', flat=True):
                if not set(lesson_outcomes).issubset(attrs['outcomes']):
                    raise serializers.ValidationError({'outcomes': 'Remove lesson outcome mappings before removing course outcomes.'})
        if self.instance and status != 'published' and self.instance.unlocks.exclude(status='archived').exists():
            raise serializers.ValidationError({'status': 'Remove dependent course prerequisites before unpublishing this course.'})
        sequential = attrs.get('sequential', getattr(self.instance, 'sequential', False))
        if sequential and self.instance:
            for lesson in self.instance.lessons.filter(is_active=True).prefetch_related('prerequisites'):
                if any(required.position >= lesson.position for required in lesson.prerequisites.all()):
                    raise serializers.ValidationError({'sequential': 'Sequential prerequisites must precede their lessons.'})
        if status == Course.Status.PUBLISHED:
            if not self.instance:
                raise serializers.ValidationError(
                    {
                        "status": "Create a draft course and add lessons before publishing."
                    }
                )
            if not available_lessons(self.instance).exists():
                raise serializers.ValidationError(
                    {
                        "status": "A course needs at least one active lesson before publishing."
                    }
                )
        return attrs


class CourseLessonAdminSerializer(serializers.ModelSerializer):
    resources = serializers.ListField(child=serializers.DictField(), max_length=20, required=False)
    outcomes = serializers.ListField(child=serializers.CharField(max_length=500), max_length=30, required=False)
    pass_percent = serializers.IntegerField(min_value=0, max_value=100, required=False)
    class Meta:
        model = CourseLesson
        fields = [
            "id",
            "course",
            "content_version",
            "title",
            "description",
            "position",
            "is_active",
            "module", "resources", "outcomes", "estimated_minutes", "prerequisites", "assessment", "pass_percent",
            "created_at",
            "updated_at",
        ]
        read_only_fields = ["id", "created_at", "updated_at"]

    def validate(self, attrs):
        from .course_services import validate_acyclic
        course = attrs.get("course", getattr(self.instance, "course", None))
        version = attrs.get(
            "content_version", getattr(self.instance, "content_version", None)
        )
        if course and course.status == Course.Status.ARCHIVED:
            raise serializers.ValidationError(
                {"course": "Cannot add lessons to an archived course."}
            )
        if self.instance and course.pk != self.instance.course_id:
            raise serializers.ValidationError({'course': 'Lessons cannot be moved to another course.'})
        module = attrs.get('module', getattr(self.instance, 'module', None))
        if module and module.course_id != course.pk:
            raise serializers.ValidationError({'module': 'Module must belong to this course.'})
        if 'outcomes' in attrs and not set(attrs['outcomes']).issubset(course.outcomes):
            raise serializers.ValidationError({'outcomes': 'Lesson outcomes must be declared course outcomes.'})
        if self.instance and 'outcomes' in attrs and attrs['outcomes'] != self.instance.outcomes and self.instance.student_progress.exists():
            raise serializers.ValidationError({'outcomes': 'Outcome mapping cannot change after students have started this lesson.'})
        if 'prerequisites' in attrs:
            if len(attrs['prerequisites']) > 50:
                raise serializers.ValidationError({'prerequisites': 'Select at most 50 prerequisite lessons.'})
            validate_acyclic(self.instance, attrs['prerequisites'], 'prerequisites')
            if any(row.course_id != course.pk or not row.is_active for row in attrs['prerequisites']):
                raise serializers.ValidationError({'prerequisites': 'Select active lessons from this course.'})
            if course.sequential and any(row.position >= attrs.get('position', getattr(self.instance, 'position', 0)) for row in attrs['prerequisites']):
                raise serializers.ValidationError({'prerequisites': 'Sequential lesson prerequisites must have an earlier position.'})
        if course.sequential and self.instance and 'position' in attrs:
            if any(required.position >= attrs['position'] for required in self.instance.prerequisites.all()) or self.instance.unlocks.filter(is_active=True, position__lte=attrs['position']).exists():
                raise serializers.ValidationError({'position': 'The position must preserve prerequisite ordering.'})
        if course.enrollments.exists():
            if self.instance and ('position' in attrs and attrs['position'] != self.instance.position or 'prerequisites' in attrs and set(row.pk for row in attrs['prerequisites']) != set(self.instance.prerequisites.values_list('pk', flat=True))):
                raise serializers.ValidationError('Lesson sequencing cannot change after course enrollment.')
            if not self.instance and course.sequential and course.lessons.filter(position__gte=attrs.get('position', 0)).exists():
                raise serializers.ValidationError({'position': 'Append new lessons after existing lessons in an enrolled sequential course.'})
        if self.instance and ('content_version' in attrs or 'assessment' in attrs or 'pass_percent' in attrs) and self.instance.student_progress.exists():
            if any(getattr(self.instance, key) != attrs[key] for key in ('content_version', 'assessment', 'pass_percent') if key in attrs):
                raise serializers.ValidationError('Create a new lesson when changing material or assessment after students have started it.')
        assessment = attrs.get('assessment', getattr(self.instance, 'assessment', None))
        if assessment and (not assessment.published or assessment.generated):
            raise serializers.ValidationError({'assessment': 'Select a published, reviewed assessment.'})
        if assessment:
            from knowledge.models import Topic
            topic_ids = {str(row['topic_id']) for row in assessment.questions if row.get('topic_id')}
            allowed = {str(pk) for pk in Topic.objects.filter(pk__in=topic_ids, subject=course.subject).values_list('pk', flat=True)}
            if not assessment.questions or not topic_ids or topic_ids != allowed or any(row.get('kind') != 'mcq' or not row.get('topic_id') for row in assessment.questions):
                raise serializers.ValidationError({'assessment': 'Use a scored MCQ assessment covering this course subject.'})
        if not assessment and attrs.get('pass_percent', getattr(self.instance, 'pass_percent', 0)):
            raise serializers.ValidationError({'pass_percent': 'A passing score requires an assessment.'})
        if attrs.get('estimated_minutes', 1) < 1 or attrs.get('estimated_minutes', 1) > 1440:
            raise serializers.ValidationError({'estimated_minutes': 'Use 1 to 1440 minutes.'})
        if 'resources' in attrs:
            resources = LessonResourceSerializer(data=attrs['resources'], many=True)
            resources.is_valid(raise_exception=True)
            attrs['resources'] = resources.validated_data
        if version:
            if (
                version.status != "published"
                or version.content.active_version_id != version.pk
                or not version.content.is_active
                or version.content.topic_id not in visible_topic_ids()
            ):
                raise serializers.ValidationError(
                    {"content_version": "Select the active reviewed content version."}
                )
            if course and version.content.topic.subject_id != course.subject_id:
                raise serializers.ValidationError(
                    {"content_version": "Lesson content must match the course subject."}
                )
        return attrs


class CourseLessonContentSerializer(serializers.ModelSerializer):
    class Meta:
        model = ContentVersion
        fields = [
            "id",
            "title",
            "description",
            "explanation",
            "code_examples",
            "sources",
            "formulas", "definitions",
        ]


class CourseLessonSerializer(serializers.ModelSerializer):
    content = CourseLessonContentSerializer(source="content_version", read_only=True)
    topic = serializers.UUIDField(source='content_version.content.topic_id', read_only=True)
    chapter = serializers.UUIDField(source='content_version.content.topic.parent_id', read_only=True, allow_null=True)
    chapter_title = serializers.CharField(source='content_version.content.topic.parent.name', read_only=True, default='')
    content_id = serializers.UUIDField(source='content_version.content_id', read_only=True)

    class Meta:
        model = CourseLesson
        fields = ["id", "title", "description", "position", "content", "content_id", "topic", "chapter", "chapter_title", "module", "resources", "outcomes", "estimated_minutes", "assessment", "pass_percent"]


class CourseSerializer(serializers.ModelSerializer):
    subject_name = serializers.CharField(source="subject.name", read_only=True)
    lessons_count = serializers.IntegerField(read_only=True)
    prerequisites = serializers.PrimaryKeyRelatedField(many=True, read_only=True)

    class Meta:
        model = Course
        fields = [
            "id",
            "subject",
            "subject_name",
            "title",
            "slug",
            "description",
            "lessons_count",
            "published_at",
            "created_at",
            "updated_at",
            "category", "outcomes", "sequential", "prerequisites",
        ]
        read_only_fields = fields


class CourseEnrollmentSerializer(serializers.ModelSerializer):
    course = serializers.PrimaryKeyRelatedField(
        queryset=Course.objects.filter(
            status=Course.Status.PUBLISHED, subject__is_active=True
        )
    )
    course_title = serializers.CharField(source="course.title", read_only=True)
    progress_percent = serializers.SerializerMethodField()
    status = serializers.SerializerMethodField()
    completed_at = serializers.SerializerMethodField()

    class Meta:
        model = CourseEnrollment
        fields = [
            "id",
            "course",
            "course_title",
            "status",
            "progress_percent",
            "created_at",
            "completed_at",
        ]
        read_only_fields = ["id", "status", "created_at", "completed_at"]

    def get_progress_percent(self, enrollment) -> int:
        total, done = self._counts(enrollment)
        return round(done * 100 / total) if total else 0

    def get_status(self, enrollment) -> str:
        total, done = self._counts(enrollment)
        return 'completed' if total and done == total else 'active'

    @extend_schema_field(serializers.DateTimeField(allow_null=True))
    def get_completed_at(self, enrollment):
        return enrollment.completed_at if self.get_status(enrollment) == 'completed' else None

    def _counts(self, enrollment):
        from .course_services import completion
        if not hasattr(self, '_completion_cache'):
            self._completion_cache = {}
        if enrollment.pk not in self._completion_cache:
            self._completion_cache[enrollment.pk] = completion(enrollment)
        return self._completion_cache[enrollment.pk]

    def create(self, validated_data):
        from .course_services import available_lessons, blocked_courses, reconcile
        course = validated_data['course']
        if not available_lessons(course).exists():
            raise serializers.ValidationError({'course': 'This course has no available reviewed lessons.'})
        blocked = blocked_courses(self.context['request'].user, course)
        if blocked:
            raise serializers.ValidationError({'course': 'Complete prerequisite courses before enrolling.', 'prerequisites': blocked})
        enrollment, _ = CourseEnrollment.objects.get_or_create(
            owner=self.context["request"].user, course=validated_data["course"]
        )
        reconcile(enrollment)
        return enrollment


class LessonProgressUpdateSerializer(serializers.Serializer):
    lesson = serializers.UUIDField()
    completed = serializers.BooleanField(required=False)
    bookmarked = serializers.BooleanField(required=False)

    def validate(self, attrs):
        if "completed" not in attrs and "bookmarked" not in attrs:
            raise serializers.ValidationError(
                "Provide completed and/or bookmarked to update lesson progress."
            )
        return attrs


class LessonProgressSerializer(serializers.ModelSerializer):
    lesson_title = serializers.CharField(source="lesson.title", read_only=True)
    position = serializers.IntegerField(source="lesson.position", read_only=True)

    class Meta:
        model = LessonProgress
        fields = [
            "lesson",
            "lesson_title",
            "position",
            "completed",
            "bookmarked",
            "completed_at",
        ]
        read_only_fields = fields


def validate_course_url(value):
    from urllib.parse import urlsplit
    from ipaddress import ip_address
    parts = urlsplit(value)
    if parts.scheme != 'https' or parts.username or parts.password or not parts.hostname or '.' not in parts.hostname or parts.hostname.lower().endswith(('.localhost', '.local', '.internal')):
        raise serializers.ValidationError('Use a public HTTPS URL without embedded credentials.')
    try:
        if not ip_address(parts.hostname).is_global:
            raise serializers.ValidationError('Private network URLs are not allowed.')
    except ValueError:
        pass
    return value


class LessonResourceSerializer(serializers.Serializer):
    kind = serializers.ChoiceField(choices=['video', 'pdf'])
    title = serializers.CharField(max_length=200)
    url = serializers.URLField(max_length=1000, validators=[validate_course_url])
    license = serializers.CharField(max_length=300)
    attribution = serializers.CharField(max_length=300)


class CourseModuleSerializer(serializers.ModelSerializer):
    class Meta:
        model = CourseModule
        fields = ['id', 'course', 'title', 'description', 'position', 'created_at', 'updated_at']
        read_only_fields = ['id', 'created_at', 'updated_at']

    def validate(self, attrs):
        course = attrs.get('course', getattr(self.instance, 'course', None))
        if course.status == 'archived':
            raise serializers.ValidationError({'course': 'Archived courses cannot be edited.'})
        if self.instance and course.pk != self.instance.course_id:
            raise serializers.ValidationError({'course': 'Modules cannot be moved between courses.'})
        return attrs


class CourseFeedbackSerializer(serializers.ModelSerializer):
    rating = serializers.IntegerField(min_value=1, max_value=5)
    comment = serializers.CharField(max_length=3000, allow_blank=True, required=False)

    class Meta:
        model = CourseFeedback
        fields = ['id', 'rating', 'comment', 'created_at', 'updated_at']
        read_only_fields = ['id', 'created_at', 'updated_at']


class CourseLiveClassSerializer(serializers.ModelSerializer):
    meeting_url = serializers.URLField(max_length=1000, validators=[validate_course_url])

    class Meta:
        model = CourseLiveClass
        fields = ['id', 'course', 'title', 'description', 'starts_at', 'ends_at', 'meeting_url', 'cancelled', 'created_at', 'updated_at']
        read_only_fields = ['id', 'created_at', 'updated_at']

    def validate(self, attrs):
        course = attrs.get('course', getattr(self.instance, 'course', None))
        if self.instance and course.pk != self.instance.course_id:
            raise serializers.ValidationError({'course': 'Classes cannot be moved between courses.'})
        if course.status == 'archived':
            raise serializers.ValidationError({'course': 'Archived courses cannot be edited.'})
        start = attrs.get('starts_at', getattr(self.instance, 'starts_at', None))
        end = attrs.get('ends_at', getattr(self.instance, 'ends_at', None))
        if end <= start:
            raise serializers.ValidationError({'ends_at': 'Class must end after it starts.'})
        return attrs


class CourseRecommendationSerializer(serializers.Serializer):
    course = CourseSerializer()
    reasons = serializers.ListField(child=serializers.CharField())


class CourseRecommendationsSerializer(serializers.Serializer):
    method = serializers.CharField()
    results = CourseRecommendationSerializer(many=True)


class CourseProgressLessonSerializer(CourseLessonSerializer):
    completed = serializers.BooleanField()
    bookmarked = serializers.BooleanField()
    completed_at = serializers.DateTimeField(allow_null=True)
    blocked_by = serializers.ListField(child=serializers.UUIDField())

    class Meta(CourseLessonSerializer.Meta):
        fields = CourseLessonSerializer.Meta.fields + ['completed', 'bookmarked', 'completed_at', 'blocked_by']


class CourseProgressSerializer(serializers.Serializer):
    enrollment = serializers.UUIDField()
    status = serializers.ChoiceField(choices=CourseEnrollment.Status.choices)
    completed_lessons = serializers.IntegerField()
    total_lessons = serializers.IntegerField()
    progress_percent = serializers.IntegerField()
    next_lesson = serializers.UUIDField(allow_null=True)
    recommendation_reason = serializers.CharField(allow_null=True)
    lessons = CourseProgressLessonSerializer(many=True)


class CourseProgressResultSerializer(serializers.Serializer):
    progress = LessonProgressSerializer()
    enrollment = CourseEnrollmentSerializer()


class CourseAnalyticsLessonSerializer(serializers.Serializer):
    lesson = serializers.UUIDField()
    title = serializers.CharField()
    completed_students = serializers.IntegerField()


class CourseOutcomeProgressSerializer(serializers.Serializer):
    outcome = serializers.CharField()
    required_lessons = serializers.IntegerField()
    completed_students = serializers.IntegerField()
    completion_percent = serializers.IntegerField()
    coverage_status = serializers.ChoiceField(choices=['mapped', 'unmapped'])


class CourseAnalyticsSerializer(serializers.Serializer):
    enrollments = serializers.IntegerField()
    completed = serializers.IntegerField()
    completion_percent = serializers.IntegerField()
    feedback_count = serializers.IntegerField()
    average_rating = serializers.FloatField(allow_null=True)
    outcomes = serializers.ListField(child=serializers.CharField())
    outcome_progress = CourseOutcomeProgressSerializer(many=True)
    outcome_measurement = serializers.CharField()
    lessons = CourseAnalyticsLessonSerializer(many=True)


class CourseAssessmentOptionSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    title = serializers.CharField()
