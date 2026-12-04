from django.contrib import admin

from .models import (
    AcademicEvent,
    Course,
    CourseEnrollment,
    CourseLesson,
    CourseModule,
    CourseLiveClass,
    CourseFeedback,
    Flashcard,
    FlashcardDeck,
    FlashcardReview,
    StudyPlan,
    StudyTask,
)

admin.site.register(
    [
        StudyPlan,
        StudyTask,
        FlashcardDeck,
        Flashcard,
        FlashcardReview,
        AcademicEvent,
        Course,
        CourseLesson,
        CourseModule,
        CourseLiveClass,
        CourseFeedback,
        CourseEnrollment,
    ]
)
