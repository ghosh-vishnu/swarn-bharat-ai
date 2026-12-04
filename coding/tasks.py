from celery import shared_task

from .models import Execution
from .services import enqueue, process


@shared_task(acks_late=True, soft_time_limit=190, time_limit=210)
def process_execution(pk):
    process(pk)


@shared_task
def recover_executions():
    for pk in (
        Execution.objects.filter(state__in=["pending", "dispatching", "running"])
        .values_list("pk", flat=True)
        .iterator()
    ):
        enqueue(pk)
