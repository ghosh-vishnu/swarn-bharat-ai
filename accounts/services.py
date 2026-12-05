import hashlib
import logging
import secrets
from datetime import timedelta

from django.conf import settings
from django.contrib.auth.models import Group
from django.core.mail import send_mail
from django.db import IntegrityError, transaction
from django.utils import timezone
from django.utils.module_loading import import_string
from rest_framework.exceptions import APIException, ValidationError
from rest_framework_simplejwt.token_blacklist.models import (
    BlacklistedToken,
    OutstandingToken,
)

from .models import AccountToken, StudentProfile, User

logger = logging.getLogger(__name__)
MAX_RESET_OTP_ATTEMPTS = 5


def _account_token_digest(raw, token_id=None):
    value = f'{token_id}:{raw}' if token_id else raw
    return hashlib.sha256(value.encode()).hexdigest()


class DeliveryUnavailable(APIException):
    status_code = 503
    default_detail = 'Verification delivery is temporarily unavailable. Try again later.'
    default_code = 'delivery_unavailable'


@transaction.atomic
def register_student(validated_data, profile_data=None):
    from operations.policy import platform_policy
    if not platform_policy().registration_enabled:
        raise ValidationError("New registrations are temporarily disabled.")
    try:
        with transaction.atomic():
            user = User.objects.create_user(**validated_data)
            group, _ = Group.objects.get_or_create(name='student')
            user.groups.add(group)
            if profile_data:
                profile = StudentProfile.objects.select_for_update().get(user=user)
                for field, value in profile_data.items():
                    setattr(profile, field, value)
                profile.save()
    except IntegrityError:
        raise ValidationError({'detail': 'An account with these details already exists.'})
    return user


@transaction.atomic
def update_preferences(user, data):
    User.objects.select_for_update().get(pk=user.pk)
    profile = StudentProfile.objects.select_for_update().get(user=user)
    for field, value in data.items():
        setattr(profile, field, value)
    required = ('qualification', 'course', 'learning_goal')
    if not all(getattr(profile, field).strip() for field in required):
        profile.onboarding_completed_at = None
    profile.save()
    from .models import Qualification
    from .profiles import ACADEMIC_FIELDS
    changes = {source: data[destination] for source, destination in ACADEMIC_FIELDS.items() if destination in data}
    if changes:
        if any(not value.strip() for key, value in changes.items() if key != 'department') and Qualification.objects.filter(owner=user, is_primary=True).exists():
            raise ValidationError('Primary qualification fields cannot be blank; edit or delete the qualification instead.')
        Qualification.objects.filter(owner=user, is_primary=True).update(**changes, updated_at=timezone.now())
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
    is_password_reset = purpose == AccountToken.Purpose.RESET
    raw = f'{secrets.randbelow(1_000_000):06d}' if is_password_reset else secrets.token_urlsafe(32)
    with transaction.atomic():
        user = User.objects.select_for_update().get(pk=user.pk)
        if not user.is_active or user.status != User.Status.ACTIVE:
            raise ValidationError({'detail': 'Account is not active.'})
        destination = user.mobile if purpose == AccountToken.Purpose.MOBILE else user.email
        if not destination:
            raise ValidationError({'detail': 'No destination configured.'})
        AccountToken.objects.filter(user=user, purpose=purpose, consumed_at=None).update(consumed_at=timezone.now())
        token = AccountToken(
            user=user,
            purpose=purpose,
            destination=destination,
            expires_at=timezone.now() + timedelta(
                minutes=(
                    settings.PASSWORD_RESET_OTP_TTL_MINUTES
                    if is_password_reset
                    else settings.ACCOUNT_TOKEN_TTL_MINUTES
                )
            ),
        )
        token.digest = _account_token_digest(raw, token.pk if is_password_reset else None)
        token.save()
        # Delivery failures roll back token issuance; credentials never enter API responses.
        try:
            if purpose == AccountToken.Purpose.MOBILE:
                import_string(settings.SMS_BACKEND)(destination, raw)
            else:
                if is_password_reset:
                    subject = 'Swarn Bharat password reset code'
                    body = (
                        f'Your password reset OTP is: {raw}\n'
                        f'This code expires in {settings.PASSWORD_RESET_OTP_TTL_MINUTES} minutes. '
                        'If you did not request a password reset, you can ignore this email.'
                    )
                else:
                    subject = 'Swarn Bharat account verification'
                    body = (
                        f'Purpose: {purpose}\nOne-time token: {raw}\n'
                        f'Expires in {settings.ACCOUNT_TOKEN_TTL_MINUTES} minutes.'
                    )
                count = send_mail(subject, body, settings.DEFAULT_FROM_EMAIL, [destination])
                if count != 1:
                    raise RuntimeError('Message not accepted.')
        except Exception as exc:
            logger.warning(
                'Account token delivery failed for channel %s (%s).',
                purpose,
                type(exc).__name__,
            )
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


def consume_account_token(raw, purpose, password=None, email=None):
    if purpose == AccountToken.Purpose.RESET and email is not None:
        if not _consume_password_reset_otp(raw, email, password):
            raise ValidationError({'token': 'Invalid or expired reset code.'})
        return
    _consume_account_token(raw, purpose, password)


@transaction.atomic
def _consume_password_reset_otp(raw, email, password):
    email = email.strip().lower()
    candidate = (
        AccountToken.objects.filter(
            user__email__iexact=email,
            purpose=AccountToken.Purpose.RESET,
            destination__iexact=email,
            consumed_at=None,
        )
        .order_by('-created_at')
        .first()
    )
    if not candidate:
        return False
    user = User.objects.select_for_update().filter(pk=candidate.user_id).first()
    if not user:
        return False
    token = AccountToken.objects.select_for_update().get(pk=candidate.pk)
    if (
        token.consumed_at
        or token.expires_at <= timezone.now()
        or not user.is_active
        or user.status != User.Status.ACTIVE
        or token.failed_attempts >= MAX_RESET_OTP_ATTEMPTS
    ):
        return False
    expected_digest = _account_token_digest(raw, token.pk)
    if not secrets.compare_digest(token.digest, expected_digest):
        token.failed_attempts += 1
        fields = ['failed_attempts', 'updated_at']
        if token.failed_attempts >= MAX_RESET_OTP_ATTEMPTS:
            token.consumed_at = timezone.now()
            fields.append('consumed_at')
        token.save(update_fields=fields)
        return False
    _set_password_and_revoke_sessions(user, password)
    AccountToken.objects.filter(
        user=user, purpose=AccountToken.Purpose.RESET, consumed_at=None
    ).update(consumed_at=timezone.now())
    return True


def _set_password_and_revoke_sessions(user, password):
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


@transaction.atomic
def _consume_account_token(raw, purpose, password=None):
    # Lock the user first: serializes all token operations for that account.
    digest = _account_token_digest(raw)
    candidate = AccountToken.objects.filter(digest=digest, purpose=purpose).first()
    if not candidate:
        raise ValidationError({'token': 'Invalid or expired token.'})
    user = User.objects.select_for_update().get(pk=candidate.user_id)
    token = AccountToken.objects.select_for_update().get(pk=candidate.pk)
    if token.consumed_at or token.expires_at <= timezone.now() or not user.is_active or user.status != User.Status.ACTIVE:
        raise ValidationError({'token': 'Invalid or expired token.'})
    if purpose == AccountToken.Purpose.RESET:
        _set_password_and_revoke_sessions(user, password)
        AccountToken.objects.filter(user=user, purpose=purpose, consumed_at=None).update(consumed_at=timezone.now())
    else:
        field = 'mobile' if purpose == AccountToken.Purpose.MOBILE else 'email'
        if getattr(user, field) != token.destination:
            raise ValidationError({'token': 'Destination has changed.'})
        setattr(user, f'{field}_verified', True)
        user.save(update_fields=[f'{field}_verified', 'updated_at'])
        if field == 'email':
            from rest_framework.exceptions import PermissionDenied
            from subscriptions.wallet import claim_trial
            try:
                claim_trial(user)
            except PermissionDenied:
                # Non-eligible roles or a disabled trial policy do not block verification.
                pass
    token.consumed_at = timezone.now()
    token.save(update_fields=['consumed_at', 'updated_at'])
