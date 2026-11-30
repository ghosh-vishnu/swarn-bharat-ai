from django.contrib import admin

from common.admin import ReadOnlyAdmin

from .models import Chunk, Document, DocumentAnswer, ProcessingJob

admin.site.register(Document, ReadOnlyAdmin)
admin.site.register(ProcessingJob, ReadOnlyAdmin)
admin.site.register(Chunk, ReadOnlyAdmin)
admin.site.register(DocumentAnswer, ReadOnlyAdmin)
