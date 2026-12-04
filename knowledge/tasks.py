from celery import shared_task
from django.conf import settings


@shared_task(autoretry_for=(Exception,), retry_backoff=True, max_retries=3)
def index_academic_search():
    if not settings.EMBEDDING_API_KEY or not settings.EMBEDDING_MODEL:
        return 0
    from .semantic import index_academic_content

    return index_academic_content()
