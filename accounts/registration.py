"""Email ownership must be established before creating a student account."""
import hashlib
import secrets
from datetime import timedelta

from django.conf import settings
from django.contrib.auth.hashers import make_password
from django.core.mail import send_mail
from django.db import connection, transaction
from django.utils import timezone
from django.utils.crypto import salted_hmac
from rest_framework.exceptions import PermissionDenied, Throttled, ValidationError

from .models import PendingRegistration, User
from .services import DeliveryUnavailable, register_student


def lock_email(email):
    key = int.from_bytes(hashlib.sha256(email.encode()).digest()[:8], 'big', signed=True)
    with connection.cursor() as cursor:
        cursor.execute('SELECT pg_advisory_xact_lock(%s)', [key])


def digest(pending, otp):
    return salted_hmac('registration-otp', f'{pending.pk}:{otp}', algorithm='sha256').hexdigest()


@transaction.atomic
def start_registration(data):
    from operations.policy import platform_policy
    if not platform_policy().registration_enabled:
        raise ValidationError('New registrations are temporarily disabled.')
    data = dict(data)
    email = data['email']
    lock_email(email)
    if User.objects.filter(email__iexact=email).exists():
        raise ValidationError({'email': 'An account with this email already exists.'})
    now = timezone.now()
    pending = PendingRegistration.objects.select_for_update().filter(email=email).first()
    if pending and pending.sent_at > now - timedelta(seconds=60):
        raise Throttled(wait=60, detail='Please wait before requesting another registration code.')
    pending = pending or PendingRegistration(email=email)
    pending.full_name = data['full_name']
    pending.mobile = data.get('mobile')
    pending.password_hash = make_password(data['password'])
    pending.profile = data.get('profile', {})
    pending.failed_attempts = 0
    pending.consumed_at = None
    pending.sent_at = now
    pending.expires_at = now + timedelta(minutes=10)
    otp = f'{secrets.randbelow(1_000_000):06d}'
    pending.otp_digest = digest(pending, otp)
    pending.save()
    try:
        sent = send_mail('Swarn Bharat registration OTP',
                         f'Your registration OTP is: {otp}\nThis code expires in 10 minutes. '
                         'Do not share this code with anyone.',
                         settings.DEFAULT_FROM_EMAIL, [email])
        if sent != 1:
            raise DeliveryUnavailable()
    except Exception:  # noqa: BLE001 -- delivery failures must not expose SMTP credentials
        raise DeliveryUnavailable() from None
    return pending


def confirm_registration(registration_id, otp):
    user = None
    with transaction.atomic():
        candidate = PendingRegistration.objects.filter(pk=registration_id).first()
        if candidate:
            lock_email(candidate.email)
            pending = PendingRegistration.objects.select_for_update().get(pk=candidate.pk)
            now = timezone.now()
            if not pending.consumed_at and pending.expires_at > now and pending.failed_attempts < 5:
                if secrets.compare_digest(pending.otp_digest, digest(pending, otp)):
                    user = register_student({'email': pending.email, 'full_name': pending.full_name,
                                             'mobile': pending.mobile, 'password': None}, pending.profile)
                    user.password = pending.password_hash
                    user.email_verified = True
                    user.save(update_fields=['password', 'email_verified', 'updated_at'])
                    pending.consumed_at = now
                    # Remove retained registration credentials and personal profile data.
                    pending.password_hash = ''
                    pending.profile = {}
                    pending.save()
                    from subscriptions.wallet import claim_trial
                    try:
                        claim_trial(user)
                    except PermissionDenied:
                        pass
                else:
                    pending.failed_attempts += 1
                    pending.save(update_fields=['failed_attempts', 'updated_at'])
    # Raising outside the transaction preserves failed-attempt accounting.
    if user is None:
        raise ValidationError({'otp': 'Invalid, expired or already used registration code.'})
    return user
