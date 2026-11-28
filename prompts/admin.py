from django.contrib import admin

from common.admin import ReadOnlyAdmin

from .models import PromptTemplate, PromptTestResult, PromptVersion

for model in (PromptTemplate, PromptVersion, PromptTestResult):
    admin.site.register(model, ReadOnlyAdmin)
