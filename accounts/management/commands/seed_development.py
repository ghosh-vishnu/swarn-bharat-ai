from django.conf import settings
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from accounts.models import User, StudentProfile


class Command(BaseCommand):
    help = 'Create a local sample student with a password supplied interactively.'

    def add_arguments(self, parser):
        parser.add_argument('--email', default='student@example.test')

    def handle(self, *args, **options):
        if not settings.DEBUG:
            raise CommandError('Development seed requires DEBUG=True.')
        from getpass import getpass
        from django.contrib.auth.password_validation import validate_password
        from django.contrib.auth.models import Group
        from django.db import transaction
        call_command('bootstrap_roles')
        email = options['email'].lower()
        if User.objects.filter(email=email).exists():
            self.stdout.write('Sample student already exists.')
            return
        password = getpass('Sample student password: ')
        validate_password(password, User(email=email))
        with transaction.atomic():
            user = User.objects.create_user(email, password, full_name='Sample Student')
            user.groups.add(Group.objects.get(name='student'))
            StudentProfile.objects.filter(user=user).update(qualification='BCA', course='AI Fundamentals', learning_goal='Learn AI')
        self.stdout.write(self.style.SUCCESS('Sample student created.'))
