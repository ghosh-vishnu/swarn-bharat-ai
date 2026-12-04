from django.core.management.base import BaseCommand, CommandError

from knowledge.semantic import index_academic_content


class Command(BaseCommand):
    help = "Build/update embeddings for current reviewed academic content and published questions."

    def handle(self, *args, **options):
        try:
            count = index_academic_content()
        except Exception as exc:
            raise CommandError(
                f"Indexing failed ({type(exc).__name__}); configured provider and compatible dimensions are required."
            ) from None
        self.stdout.write(
            self.style.SUCCESS(f"Indexed {count} reviewed academic items.")
        )
