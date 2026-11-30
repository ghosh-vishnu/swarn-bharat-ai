from django.contrib import admin

from common.admin import ReadOnlyAdmin

from .models import (
    Assessment,
    Attempt,
    PracticeAnswer,
    Question,
    QuizGeneration,
    Response,
)

admin.site.register(Question, ReadOnlyAdmin)
admin.site.register(Assessment, ReadOnlyAdmin)
admin.site.register(Attempt, ReadOnlyAdmin)
admin.site.register(Response, ReadOnlyAdmin)
admin.site.register(PracticeAnswer, ReadOnlyAdmin)
admin.site.register(QuizGeneration, ReadOnlyAdmin)
