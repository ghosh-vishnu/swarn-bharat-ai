from django.contrib import admin

from common.admin import ReadOnlyAdmin

from .models import UsageAttempt, UsageWindow

for model in (UsageAttempt, UsageWindow):
    admin.site.register(model, ReadOnlyAdmin)
