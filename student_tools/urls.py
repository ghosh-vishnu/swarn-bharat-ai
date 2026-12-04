from rest_framework.routers import SimpleRouter

from .views import (
    AcademicEventViewSet,
    FlashcardDeckViewSet,
    FlashcardReviewViewSet,
    FlashcardViewSet,
    StudyPlanViewSet,
    StudyTaskViewSet,
)

from .course_views import (CourseAdminViewSet, CourseEnrollmentViewSet, CourseLessonAdminViewSet, CourseViewSet, CourseModuleAdminViewSet, CourseLiveClassAdminViewSet)

router = SimpleRouter(trailing_slash=False)
from .productivity import SessionViewSet, GoalViewSet
router.register('study-sessions', SessionViewSet, basename='study-session')
router.register('productivity-goals', GoalViewSet, basename='productivity-goal')
router.register("study-plans", StudyPlanViewSet, basename="study-plan")
router.register("study-tasks", StudyTaskViewSet, basename="study-task")
router.register("flashcard-decks", FlashcardDeckViewSet, basename="flashcard-deck")
router.register("flashcards", FlashcardViewSet, basename="flashcard")
router.register(
    "flashcard-reviews", FlashcardReviewViewSet, basename="flashcard-review"
)
router.register("calendar-events", AcademicEventViewSet, basename="calendar-event")
router.register("courses", CourseViewSet, basename="course")
router.register("admin/courses", CourseAdminViewSet, basename="course-admin")
router.register(
    "admin/course-lessons", CourseLessonAdminViewSet, basename="course-lesson-admin"
)
router.register(
    "course-enrollments", CourseEnrollmentViewSet, basename="course-enrollment"
)

router.register("admin/course-modules", CourseModuleAdminViewSet, basename="course-module-admin")
router.register("admin/course-live-classes", CourseLiveClassAdminViewSet, basename="course-live-class-admin")

urlpatterns = router.urls
