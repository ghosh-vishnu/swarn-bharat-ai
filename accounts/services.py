import hashlib
import secrets
import logging
from datetime import timedelta

from django.conf import settings
from django.contrib.auth.models import Group
from django.core.mail import send_mail
from django.db import IntegrityError, transaction
from django.utils import timezone
from django.utils.module_loading import import_string
from rest_framework.exceptions import APIException, ValidationError
from rest_framework_simplejwt.token_blacklist.models import OutstandingToken, BlacklistedToken

from .models import AccountToken, StudentProfile, User

logger = logging.getLogger(__name__)


class DeliveryUnavailable(APIException):
    status_code = 503
    default_detail = 'Verification delivery is temporarily unavailable. Try again later.'
    default_code = 'delivery_unavailable'


@transaction.atomic
def register_student(validated_data):
    try:
        with transaction.atomic():
            user = User.objects.create_user(**validated_data)
            group, _ = Group.objects.get_or_create(name='student')
            user.groups.add(group)
    except IntegrityError:
        raise ValidationError({'detail': 'An account with these details already exists.'})
    return user


@transaction.atomic
def update_preferences(user, data):
    profile = StudentProfile.objects.select_for_update().get(user=user)
    for field, value in data.items():
        setattr(profile, field, value)
    required = ('qualification', 'course', 'learning_goal')
    if not all(getattr(profile, field).strip() for field in required):
        profile.onboarding_completed_at = None
    profile.save()
    return profile


@transaction.atomic
def complete_onboarding(user):
    profile = StudentProfile.objects.select_for_update().get(user=user)
    if not all(getattr(profile, field).strip() for field in ('qualification', 'course', 'learning_goal')):
        raise ValidationError({'detail': 'Qualification, course and learning goal are required.'})
    if not profile.onboarding_completed_at:
        profile.onboarding_completed_at = timezone.now()
        profile.save(update_fields=['onboarding_completed_at', 'updated_at'])
    return profile


def issue_account_token(user, purpose):
    if purpose == AccountToken.Purpose.MOBILE and not settings.SMS_BACKEND:
        raise ValidationError({'detail': 'Mobile verification is not configured.'})
    raw = secrets.token_urlsafe(32)
    with transaction.atomic():
        user = User.objects.select_for_update().get(pk=user.pk)
        if not user.is_active or user.status != User.Status.ACTIVE:
            raise ValidationError({'detail': 'Account is not active.'})
        destination = user.mobile if purpose == AccountToken.Purpose.MOBILE else user.email
        if not destination:
            raise ValidationError({'detail': 'No destination configured.'})
        AccountToken.objects.filter(user=user, purpose=purpose, consumed_at=None).update(consumed_at=timezone.now())
        AccountToken.objects.create(
            user=user, purpose=purpose, destination=destination,
            digest=hashlib.sha256(raw.encode()).hexdigest(),
            expires_at=timezone.now() + timedelta(minutes=settings.ACCOUNT_TOKEN_TTL_MINUTES),
        )
        # Delivery failures roll back token issuance; credentials never enter API responses.
        try:
            if purpose == AccountToken.Purpose.MOBILE:
                import_string(settings.SMS_BACKEND)(destination, raw)
            else:
                count = send_mail('Swarn Bharat account verification',
                                  f'Purpose: {purpose}\nOne-time token: {raw}\n'
                                  f'Expires in {settings.ACCOUNT_TOKEN_TTL_MINUTES} minutes.',
                                  settings.DEFAULT_FROM_EMAIL, [destination])
                if count != 1:
                    raise RuntimeError('Message not accepted.')
        except Exception:
            logger.warning('Account token delivery failed for channel %s.', purpose)
            raise DeliveryUnavailable() from None


@transaction.atomic
def update_identity(user, data):
    user = User.objects.select_for_update().get(pk=user.pk)
    for field, value in data.items():
        setattr(user, field, value)
    try:
        with transaction.atomic():
            user.save()
    except IntegrityError:
        raise ValidationError({'mobile': 'This mobile number is already registered.'})
    return user


@transaction.atomic
def set_account_status(user, status):
    user = User.objects.select_for_update().get(pk=user.pk)
    user.status = status
    user.is_active = status == User.Status.ACTIVE
    user.save(update_fields=['status', 'is_active', 'updated_at'])
    if not user.is_active:
        for token in OutstandingToken.objects.filter(user=user):
            BlacklistedToken.objects.get_or_create(token=token)
        AccountToken.objects.filter(user=user, consumed_at=None).update(consumed_at=timezone.now())
    return user


@transaction.atomic
def consume_account_token(raw, purpose, password=None):
    # Lock the user first: serializes all token operations for that account.
    digest = hashlib.sha256(raw.encode()).hexdigest()
    candidate = AccountToken.objects.filter(digest=digest, purpose=purpose).first()
    if not candidate:
        raise ValidationError({'token': 'Invalid or expired token.'})
    user = User.objects.select_for_update().get(pk=candidate.user_id)
    token = AccountToken.objects.select_for_update().get(pk=candidate.pk)
    if token.consumed_at or token.expires_at <= timezone.now() or not user.is_active or user.status != User.Status.ACTIVE:
        raise ValidationError({'token': 'Invalid or expired token.'})
    if purpose == AccountToken.Purpose.RESET:
        from django.contrib.auth.password_validation import validate_password
        from django.core.exceptions import ValidationError as DjangoValidationError
        try:
            validate_password(password, user)
        except DjangoValidationError as exc:
            raise ValidationError({'password': exc.messages})
        user.set_password(password)
        user.save(update_fields=['password', 'updated_at'])
        for outstanding in OutstandingToken.objects.filter(user=user):
            BlacklistedToken.objects.get_or_create(token=outstanding)
        AccountToken.objects.filter(user=user, purpose=purpose, consumed_at=None).update(consumed_at=timezone.now())
    else:
        field = 'mobile' if purpose == AccountToken.Purpose.MOBILE else 'email'
        if getattr(user, field) != token.destination:
            raise ValidationError({'token': 'Destination has changed.'})
        setattr(user, f'{field}_verified', True)
        user.save(update_fields=[f'{field}_verified', 'updated_at'])
    token.consumed_at = timezone.now()
    token.save(update_fields=['consumed_at', 'updated_at'])
