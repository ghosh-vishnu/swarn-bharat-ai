from django.contrib import admin

from common.admin import ReadOnlyAdmin

from .models import AuditEvent, LearningPolicy

admin.site.register(AuditEvent, ReadOnlyAdmin)
admin.site.register(LearningPolicy, ReadOnlyAdmin)
