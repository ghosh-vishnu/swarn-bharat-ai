from django.contrib import admin

from common.admin import ReadOnlyAdmin

from .models import StudyItem, Note, NoteGeneration

admin.site.register(StudyItem, ReadOnlyAdmin)
admin.site.register([Note, NoteGeneration], ReadOnlyAdmin)
