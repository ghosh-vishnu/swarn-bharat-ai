from django.contrib import admin

from common.admin import ReadOnlyAdmin

from .models import ModelConfig, Provider, TaskRoute

for model in (Provider, ModelConfig, TaskRoute):
    admin.site.register(model, ReadOnlyAdmin)
