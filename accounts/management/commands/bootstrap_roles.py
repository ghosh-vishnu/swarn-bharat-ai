from django.contrib.auth.models import Group, Permission
from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = "Create idempotent student, content reviewer and admin groups."

    def handle(self, *args, **options):
        for name in ("student", "content_reviewer", "admin"):
            group, _ = Group.objects.get_or_create(name=name)
            if name == "admin":
                group.permissions.add(
                    *Permission.objects.filter(
                        content_type__app_label="accounts",
                        codename__in=[
                            "view_user",
                            "change_user",
                            "view_studentprofile",
                            "change_studentprofile",
                        ],
                    )
                )
            if name in ("admin", "content_reviewer"):
                modules = ["knowledge", "prompts", "ai_tutor", "assessments"]
                if name == "admin":
                    modules += ["ai_providers", "usage", "documents", "subscriptions", "reporting"]
                group.permissions.add(
                    *Permission.objects.filter(
                        content_type__app_label__in=modules,
                        codename__startswith="view_",
                    )
                )
        self.stdout.write(
            self.style.SUCCESS(
                "Roles initialized. Super admins use Django is_superuser."
            )
        )
