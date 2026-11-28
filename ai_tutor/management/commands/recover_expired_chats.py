from django.core.management.base import BaseCommand

from ai_tutor.services import recover_expired


class Command(BaseCommand):
    help = "Finalize expired in-flight chat requests after interrupted workers."

    def handle(self, *args, **options):
        self.stdout.write(f"Recovered {recover_expired()} expired requests.")
