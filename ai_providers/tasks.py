from celery import shared_task
from django.utils import timezone


@shared_task
def run_evaluation(run_id):
    from .evaluations import execute_evaluation

    execute_evaluation(run_id)


@shared_task
def dispatch_evaluations():
    from .models import EvaluationRun

    EvaluationRun.objects.filter(state="running", deadline__lt=timezone.now()).update(
        state="failed"
    )
    for pk in EvaluationRun.objects.filter(state="queued").values_list("pk", flat=True)[
        :5
    ]:
        run_evaluation.delay(str(pk))
