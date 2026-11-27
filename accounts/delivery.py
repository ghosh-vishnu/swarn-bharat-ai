from django.conf import settings
from django.core.exceptions import ImproperlyConfigured


def console_sms(destination: str, token: str) -> None:
    """Local development delivery; replace SMS_BACKEND for real SMS delivery."""
    if not settings.DEBUG:
        raise ImproperlyConfigured('Console SMS requires DEBUG=True.')
    print(f'[Local SMS] To: {destination}\nOne-time token: {token}')
