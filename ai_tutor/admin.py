from django.contrib import admin

from common.admin import ReadOnlyAdmin

from .models import AnswerFeedback, ChatRun, Conversation, Message, MessageSource

for model in (Conversation, Message, MessageSource, ChatRun, AnswerFeedback):
    admin.site.register(model, ReadOnlyAdmin)
