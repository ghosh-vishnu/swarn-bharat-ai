import uuid

from django.conf import settings
from django.contrib.auth.base_user import BaseUserManager
from django.contrib.auth.models import AbstractUser, Group
from django.core.validators import RegexValidator
from django.db import models, transaction
from django.db.models.signals import post_save
from django.db.models.functions import Lower
from django.dispatch import receiver

from common.models import TimestampedModel

mobile_validator = RegexValidator(r'^\+[1-9]\d{7,14}$', 'Use E.164 format, for example +919876543210.')


class UserManager(BaseUserManager):
    use_in_migrations = True

    def create_user(self, email, password=None, **extra_fields):
        if not email:
            raise ValueError('Email is required.')
        user = self.model(email=self.normalize_email(email).lower(), **extra_fields)
        user.set_password(password)
        user.save(using=self._db)
        return user

    def create_superuser(self, email, password=None, **extra_fields):
        extra_fields.setdefault('is_staff', True)
        extra_fields.setdefault('is_superuser', True)
        if not extra_fields['is_staff'] or not extra_fields['is_superuser']:
            raise ValueError('Superuser must have staff and superuser permissions.')
        return self.create_user(email, password, **extra_fields)


class User(AbstractUser):
    class Status(models.TextChoices):
        ACTIVE = 'active', 'Active'
        SUSPENDED = 'suspended', 'Suspended'
        INACTIVE = 'inactive', 'Inactive'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    username = None
    first_name = None
    last_name = None
    email = models.EmailField(unique=True)
    full_name = models.CharField(max_length=150)
    mobile = models.CharField(max_length=16, validators=[mobile_validator], unique=True, null=True, blank=True)
    email_verified = models.BooleanField(default=False)
    mobile_verified = models.BooleanField(default=False)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.ACTIVE, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)
    token_version = models.PositiveIntegerField(default=0, editable=False)
    USERNAME_FIELD = 'email'
    REQUIRED_FIELDS = ['full_name']
    objects = UserManager()

    class Meta:
        constraints = [
            models.UniqueConstraint(Lower('email'), name='accounts_email_case_insensitive'),
            models.CheckConstraint(condition=models.Q(status__in=['active', 'suspended', 'inactive']), name='accounts_valid_status'),
        ]

    def get_full_name(self):
        return self.full_name

    @transaction.atomic
    def save(self, *args, **kwargs):
        self.email = self.email.strip().lower()
        self.mobile = self.mobile or None
        previous = None
        if not self._state.adding:
            previous = type(self).objects.select_for_update().filter(pk=self.pk).first()
        changed = {'email', 'mobile'}
        if self.status != self.Status.ACTIVE:
            self.is_active = False
        elif not self.is_active:
            self.status = self.Status.INACTIVE
        changed.update(['status', 'is_active'])
        if previous:
            self.token_version = previous.token_version
            if (previous.status != self.status or previous.is_active != self.is_active):
                self.token_version += 1
                changed.add('token_version')
            for field in ('email', 'mobile'):
                if getattr(previous, field) != getattr(self, field):
                    setattr(self, f'{field}_verified', False)
                    changed.add(f'{field}_verified')
        if kwargs.get('update_fields') is not None:
            kwargs['update_fields'] = set(kwargs['update_fields']) | changed
        super().save(*args, **kwargs)

    def get_short_name(self):
        return self.full_name.split()[0] if self.full_name else self.email


class StudentProfile(TimestampedModel):
    class Experience(models.TextChoices):
        BEGINNER = 'beginner', 'Beginner'
        INTERMEDIATE = 'intermediate', 'Intermediate'
        ADVANCED = 'advanced', 'Advanced'

    class Language(models.TextChoices):
        ENGLISH = 'en', 'English'
        HINDI = 'hi', 'Hindi'
        HINGLISH = 'hinglish', 'Hinglish'

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='profile')
    institution = models.CharField(max_length=200, blank=True)
    qualification = models.CharField(max_length=150, blank=True)
    course = models.CharField(max_length=150, blank=True)
    department = models.CharField(max_length=150, blank=True)
    semester = models.CharField(max_length=50, blank=True)
    academic_history = models.TextField(blank=True)
    career_interests = models.TextField(blank=True)
    ai_experience = models.CharField(max_length=20, choices=Experience.choices, default=Experience.BEGINNER)
    learning_goal = models.CharField(max_length=1000, blank=True)
    preferred_language = models.CharField(max_length=10, choices=Language.choices, default=Language.ENGLISH)
    onboarding_completed_at = models.DateTimeField(null=True, blank=True)


class Qualification(TimestampedModel):
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='qualifications')
    degree = models.CharField(max_length=150)
    institution = models.CharField(max_length=200)
    field_of_study = models.CharField(max_length=150)
    department = models.CharField(max_length=150, blank=True)
    start_year = models.PositiveSmallIntegerField()
    end_year = models.PositiveSmallIntegerField(null=True, blank=True)
    status = models.CharField(max_length=16, choices=[('in_progress', 'In progress'), ('completed', 'Completed')])
    grade = models.CharField(max_length=80, blank=True)
    is_primary = models.BooleanField(default=False)

    class Meta:
        ordering = ['-is_primary', '-start_year', '-created_at', '-id']
        constraints = [
            models.UniqueConstraint(fields=['owner'], condition=models.Q(is_primary=True), name='one_primary_qualification'),
            models.CheckConstraint(condition=models.Q(start_year__gte=1900) & (models.Q(end_year__isnull=True) | models.Q(end_year__gte=models.F('start_year'))), name='qualification_valid_years'),
            models.CheckConstraint(condition=models.Q(status='in_progress') | models.Q(status='completed', end_year__isnull=False), name='qualification_valid_status'),
        ]


class PendingRegistration(TimestampedModel):
    email = models.EmailField(unique=True)
    full_name = models.CharField(max_length=150)
    mobile = models.CharField(max_length=16, null=True, blank=True)
    password_hash = models.CharField(max_length=128)
    profile = models.JSONField(default=dict)
    otp_digest = models.CharField(max_length=64)
    expires_at = models.DateTimeField(db_index=True)
    failed_attempts = models.PositiveSmallIntegerField(default=0)
    consumed_at = models.DateTimeField(null=True, blank=True)
    sent_at = models.DateTimeField()


class AccountToken(TimestampedModel):
    class Purpose(models.TextChoices):
        EMAIL = 'email', 'Email verification'
        MOBILE = 'mobile', 'Mobile verification'
        RESET = 'reset', 'Password reset'

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='account_tokens')
    purpose = models.CharField(max_length=10, choices=Purpose.choices)
    digest = models.CharField(max_length=64, unique=True)
    destination = models.CharField(max_length=254)
    expires_at = models.DateTimeField(db_index=True)
    consumed_at = models.DateTimeField(null=True, blank=True)
    failed_attempts = models.PositiveSmallIntegerField(default=0)

    class Meta:
        indexes = [models.Index(fields=['user', 'purpose'])]


@receiver(post_save, sender=User)
def ensure_student_profile(sender, instance, created, raw=False, using=None, **kwargs):
    if created and not raw:
        StudentProfile.objects.using(using).get_or_create(user=instance)
        if not instance.is_staff and not instance.is_superuser:
            group, _ = Group.objects.using(using).get_or_create(name='student')
            instance.groups.add(group)
