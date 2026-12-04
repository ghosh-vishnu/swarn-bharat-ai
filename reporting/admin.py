from django.contrib import admin

from common.admin import ReadOnlyAdmin

from .models import AuditEvent, LearningPolicy, Notification

admin.site.register(AuditEvent, ReadOnlyAdmin)
admin.site.register(LearningPolicy, ReadOnlyAdmin)
admin.site.register(Notification, ReadOnlyAdmin)
