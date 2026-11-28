from django.contrib import admin

from common.admin import ReadOnlyAdmin

from .models import ContentVersion, LearningContent, Subject, Topic

for model in (Subject, Topic, LearningContent, ContentVersion):
    admin.site.register(model, ReadOnlyAdmin)
