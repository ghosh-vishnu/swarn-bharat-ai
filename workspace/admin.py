from django.contrib import admin

from common.admin import ReadOnlyAdmin

from .models import StudyItem

admin.site.register(StudyItem, ReadOnlyAdmin)
