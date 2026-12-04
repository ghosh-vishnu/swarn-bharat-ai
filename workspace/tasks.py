from celery import shared_task


@shared_task(acks_late=True, reject_on_worker_lost=True)
def generate_note(job_id):
    from .notes_services import execute_generation
    execute_generation(job_id)


@shared_task
def recover_note_generations():
    from .notes_services import recover_generations
    return recover_generations()
