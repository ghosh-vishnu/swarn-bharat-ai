from django.core.management.base import BaseCommand

from documents.runtime import runtime_status


class Command(BaseCommand):
    help = 'Check document processing prerequisites without sending data to AI providers.'

    def add_arguments(self, parser):
        parser.add_argument('--probe', action='store_true', help='Probe configured local scanner, broker/worker and PostgreSQL extension.')

    def handle(self, *args, **options):
        for key, value in runtime_status(probe=options['probe']).items():
            self.stdout.write(f'{key}: {value}')
