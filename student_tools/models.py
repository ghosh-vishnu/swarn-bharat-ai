from django.conf import settings
from django.db import models

from common.models import TimestampedModel


class StudySession(TimestampedModel):
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    request_id = models.UUIDField()
    payload_hash = models.CharField(max_length=64)
    starts_at = models.DateTimeField()
    ends_at = models.DateTimeField()
    duration_seconds = models.PositiveIntegerField()
    subject = models.ForeignKey('knowledge.Subject', null=True, blank=True, on_delete=models.PROTECT)
    topic = models.ForeignKey('knowledge.Topic', null=True, blank=True, on_delete=models.PROTECT)
    event = models.ForeignKey('AcademicEvent', null=True, blank=True, on_delete=models.SET_NULL)
    notes = models.TextField(blank=True)

    class Meta:
        ordering = ['-starts_at', 'id']
        constraints = [models.UniqueConstraint(fields=['owner', 'request_id'], name='unique_study_session_request'), models.CheckConstraint(condition=models.Q(ends_at__gt=models.F('starts_at'), duration_seconds__gte=1, duration_seconds__lte=43200), name='valid_study_session_duration')]
        indexes = [models.Index(fields=['owner', 'starts_at', 'ends_at'])]


class ProductivityGoal(TimestampedModel):
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    period = models.CharField(max_length=8, choices=[('daily', 'Daily'), ('weekly', 'Weekly')])
    starts_on = models.DateField()
    target_minutes = models.PositiveIntegerField()

    class Meta:
        ordering = ['-starts_on', 'id']
        constraints = [models.UniqueConstraint(fields=['owner', 'period', 'starts_on'], name='unique_productivity_goal'), models.CheckConstraint(condition=models.Q(target_minutes__gte=1, target_minutes__lte=5040), name='valid_productivity_target')]


class StudyPlan(TimestampedModel):
    class Status(models.TextChoices):
        ACTIVE = "active", "Active"
        COMPLETED = "completed", "Completed"
        ARCHIVED = "archived", "Archived"

    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="study_plans"
    )
    subject = models.ForeignKey(
        "knowledge.Subject",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="study_plans",
    )
    title = models.CharField(max_length=200)
    goal = models.TextField(blank=True)
    starts_on = models.DateField()
    ends_on = models.DateField()
    exam_date = models.DateField(null=True, blank=True)
    status = models.CharField(
        max_length=12, choices=Status.choices, default=Status.ACTIVE, db_index=True
    )

    class Meta:
        ordering = ["starts_on", "-created_at"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(ends_on__gte=models.F("starts_on")),
                name="study_plan_valid_dates",
            ),
            models.CheckConstraint(
                condition=models.Q(status__in=["active", "completed", "archived"]),
                name="study_plan_valid_status",
            ),
        ]
        indexes = [models.Index(fields=["owner", "status", "starts_on"])]


class StudyTask(TimestampedModel):
    class Status(models.TextChoices):
        PLANNED = "planned", "Planned"
        COMPLETED = "completed", "Completed"
        SKIPPED = "skipped", "Skipped"

    plan = models.ForeignKey(StudyPlan, on_delete=models.CASCADE, related_name="tasks")
    topic = models.ForeignKey(
        "knowledge.Topic",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="study_tasks",
    )
    title = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    scheduled_on = models.DateField()
    estimated_minutes = models.PositiveSmallIntegerField(default=30)
    position = models.PositiveIntegerField(default=0)
    status = models.CharField(
        max_length=12, choices=Status.choices, default=Status.PLANNED, db_index=True
    )
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["scheduled_on", "position", "created_at"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(estimated_minutes__gt=0),
                name="study_task_positive_duration",
            ),
            models.CheckConstraint(
                condition=models.Q(status__in=["planned", "completed", "skipped"]),
                name="study_task_valid_status",
            ),
        ]
        indexes = [models.Index(fields=["plan", "scheduled_on", "status"])]


class FlashcardDeck(TimestampedModel):
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="flashcard_decks",
    )
    subject = models.ForeignKey(
        "knowledge.Subject",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="flashcard_decks",
    )
    topic = models.ForeignKey(
        "knowledge.Topic",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="flashcard_decks",
    )
    title = models.CharField(max_length=200)
    description = models.TextField(blank=True)

    class Meta:
        ordering = ["title", "id"]
        indexes = [models.Index(fields=["owner", "updated_at"])]


class Flashcard(TimestampedModel):
    deck = models.ForeignKey(
        FlashcardDeck, on_delete=models.CASCADE, related_name="cards"
    )
    front = models.TextField()
    back = models.TextField()
    position = models.PositiveIntegerField(default=0)
    is_difficult = models.BooleanField(default=False, db_index=True)
    last_reviewed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["position", "created_at"]
        indexes = [models.Index(fields=["deck", "is_difficult", "position"])]


class FlashcardReview(TimestampedModel):
    request_id = models.UUIDField(null=True, blank=True)
    class Outcome(models.TextChoices):
        DIFFICULT = "difficult", "Difficult"
        REMEMBERED = "remembered", "Remembered"

    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="flashcard_reviews",
    )
    card = models.ForeignKey(
        Flashcard, on_delete=models.CASCADE, related_name="reviews"
    )
    outcome = models.CharField(max_length=12, choices=Outcome.choices)
    reviewed_at = models.DateTimeField()

    class Meta:
        ordering = ["-reviewed_at", "-id"]
        constraints = [models.UniqueConstraint(fields=['owner', 'request_id'], name='flashcard_review_request')]
        indexes = [models.Index(fields=["owner", "reviewed_at"])]


class AcademicEvent(TimestampedModel):
    class Kind(models.TextChoices):
        EXAM = "exam", "Exam"
        ASSIGNMENT = "assignment", "Assignment deadline"
        STUDY_SESSION = "study_session", "Study session"
        REMINDER = "reminder", "Reminder"

    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="academic_events",
    )
    subject = models.ForeignKey(
        "knowledge.Subject",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="academic_events",
    )
    topic = models.ForeignKey(
        "knowledge.Topic",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="academic_events",
    )
    title = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    kind = models.CharField(max_length=16, choices=Kind.choices, db_index=True)
    starts_at = models.DateTimeField(db_index=True)
    ends_at = models.DateTimeField()
    completed = models.BooleanField(default=False)
    course_class = models.ForeignKey('CourseLiveClass', null=True, blank=True, on_delete=models.SET_NULL, related_name='calendar_events')

    class Meta:
        ordering = ["starts_at", "id"]
        constraints = [
            models.UniqueConstraint(fields=['owner', 'course_class'], condition=models.Q(course_class__isnull=False), name='one_course_class_event_per_student'),
            models.CheckConstraint(
                condition=models.Q(ends_at__gt=models.F("starts_at")),
                name="academic_event_valid_period",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    kind__in=["exam", "assignment", "study_session", "reminder"]
                ),
                name="academic_event_valid_kind",
            ),
        ]
        indexes = [models.Index(fields=["owner", "starts_at", "kind"])]


class Course(TimestampedModel):
    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        PUBLISHED = "published", "Published"
        ARCHIVED = "archived", "Archived"

    subject = models.ForeignKey(
        "knowledge.Subject", on_delete=models.PROTECT, related_name="courses"
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="created_courses",
    )
    title = models.CharField(max_length=200)
    slug = models.SlugField(max_length=220)
    description = models.TextField(blank=True)
    status = models.CharField(
        max_length=12, choices=Status.choices, default=Status.DRAFT, db_index=True
    )
    published_at = models.DateTimeField(null=True, blank=True)
    category = models.CharField(max_length=100, blank=True, db_index=True)
    outcomes = models.JSONField(default=list, blank=True)
    sequential = models.BooleanField(default=False)
    prerequisites = models.ManyToManyField('self', symmetrical=False, blank=True, related_name='unlocks')

    class Meta:
        ordering = ["subject__position", "title", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["subject", "slug"], name="unique_course_subject_slug"
            ),
            models.CheckConstraint(
                condition=models.Q(status__in=["draft", "published", "archived"]),
                name="course_valid_status",
            ),
        ]
        indexes = [models.Index(fields=["status", "subject"])]


class CourseLesson(TimestampedModel):
    course = models.ForeignKey(Course, on_delete=models.CASCADE, related_name="lessons")
    content_version = models.ForeignKey(
        "knowledge.ContentVersion",
        on_delete=models.PROTECT,
        related_name="course_lessons",
    )
    title = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    position = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True, db_index=True)
    module = models.ForeignKey('CourseModule', null=True, blank=True, on_delete=models.PROTECT, related_name='lessons')
    resources = models.JSONField(default=list, blank=True)
    outcomes = models.JSONField(default=list, blank=True)
    estimated_minutes = models.PositiveSmallIntegerField(default=15)
    prerequisites = models.ManyToManyField('self', symmetrical=False, blank=True, related_name='unlocks')
    assessment = models.ForeignKey('assessments.Assessment', null=True, blank=True, on_delete=models.PROTECT, related_name='course_lessons')
    pass_percent = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["position", "created_at", "id"]
        indexes = [models.Index(fields=["course", "is_active", "position"])]
        constraints = [
            models.CheckConstraint(condition=models.Q(pass_percent__lte=100), name='course_lesson_valid_pass_percent'),
            models.CheckConstraint(condition=models.Q(estimated_minutes__gt=0), name='course_lesson_positive_duration'),
        ]


class CourseModule(TimestampedModel):
    course = models.ForeignKey(Course, on_delete=models.CASCADE, related_name='modules')
    title = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    position = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ['position', 'created_at', 'id']


class CourseFeedback(TimestampedModel):
    enrollment = models.OneToOneField('CourseEnrollment', on_delete=models.CASCADE, related_name='feedback')
    rating = models.PositiveSmallIntegerField()
    comment = models.TextField(blank=True)

    class Meta:
        ordering = ['-updated_at', 'id']
        constraints = [models.CheckConstraint(condition=models.Q(rating__gte=1, rating__lte=5), name='course_feedback_rating_range')]


class CourseLiveClass(TimestampedModel):
    course = models.ForeignKey(Course, on_delete=models.CASCADE, related_name='live_classes')
    title = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    starts_at = models.DateTimeField(db_index=True)
    ends_at = models.DateTimeField()
    meeting_url = models.URLField(max_length=1000)
    cancelled = models.BooleanField(default=False)

    class Meta:
        ordering = ['starts_at', 'id']
        constraints = [models.CheckConstraint(condition=models.Q(ends_at__gt=models.F('starts_at')), name='course_class_valid_period')]


class CourseEnrollment(TimestampedModel):
    class Status(models.TextChoices):
        ACTIVE = "active", "Active"
        COMPLETED = "completed", "Completed"

    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="course_enrollments",
    )
    course = models.ForeignKey(
        Course, on_delete=models.PROTECT, related_name="enrollments"
    )
    status = models.CharField(
        max_length=12, choices=Status.choices, default=Status.ACTIVE, db_index=True
    )
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["owner", "course"], name="unique_user_course_enrollment"
            ),
            models.CheckConstraint(
                condition=models.Q(status="active", completed_at__isnull=True)
                | models.Q(status="completed", completed_at__isnull=False),
                name="course_enrollment_valid_state",
            ),
        ]
        indexes = [models.Index(fields=["owner", "status"])]


class LessonProgress(TimestampedModel):
    enrollment = models.ForeignKey(
        CourseEnrollment, on_delete=models.CASCADE, related_name="lesson_progress"
    )
    lesson = models.ForeignKey(
        CourseLesson, on_delete=models.PROTECT, related_name="student_progress"
    )
    completed = models.BooleanField(default=False)
    bookmarked = models.BooleanField(default=False)
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["lesson__position", "lesson_id"]
        constraints = [
            models.UniqueConstraint(
                fields=["enrollment", "lesson"], name="unique_enrollment_lesson"
            ),
            models.CheckConstraint(
                condition=models.Q(completed=True, completed_at__isnull=False)
                | models.Q(completed=False, completed_at__isnull=True),
                name="lesson_progress_valid_state",
            ),
        ]
