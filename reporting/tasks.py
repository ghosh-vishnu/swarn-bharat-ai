from celery import shared_task

from .notifications import generate_reminders


@shared_task(autoretry_for=(Exception,), retry_backoff=True, max_retries=3)
def generate_student_reminders():
    return generate_reminders()


@shared_task(autoretry_for=(Exception,), retry_backoff=True, max_retries=3)
def generate_intelligent_reminders():
    from .notifications import generate_learning_reminders

    return generate_learning_reminders()


@shared_task
def recover_intelligence_reports():
    from .intelligence import recover_reports

    return recover_reports()
