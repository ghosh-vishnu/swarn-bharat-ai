import hashlib
import time

from django.db.models import F
from django.utils.crypto import salted_hmac

from .models import SecurityEvent


def security_event(kind, actor=None, path="", remote="", metadata=None):
    client = salted_hmac("security-client", remote).hexdigest()
    key = hashlib.sha256(
        f"{kind}:{actor.pk if actor else ''}:{path[:300]}:{client}:{int(time.time()) // 300}".encode()
    ).hexdigest()
    row, created = SecurityEvent.objects.get_or_create(
        deduplication_key=key,
        defaults={
            "kind": kind,
            "actor": actor,
            "path": path[:300],
            "client_hash": client,
            "metadata": metadata or {},
        },
    )
    if not created:
        SecurityEvent.objects.filter(pk=row.pk).update(occurrences=F("occurrences") + 1)
    return row


class SecurityEventMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        if request.path.startswith("/api/") and response.status_code in [
            401,
            403,
            429,
            500,
        ]:
            import logging

            try:
                actor = (
                    request.user
                    if getattr(request, "user", None) and request.user.is_authenticated
                    else None
                )
                security_event(
                    {
                        401: "authentication_failed",
                        403: "access_denied",
                        429: "rate_limited",
                        500: "server_error",
                    }[response.status_code],
                    actor,
                    request.path,
                    request.META.get("REMOTE_ADDR", ""),
                    {"method": request.method},
                )
            except Exception:  # noqa: BLE001 - Record sanitized integration failures; never expose provider credentials.
                # Monitoring failures cannot replace an authentication/error response.
                logging.getLogger(__name__).error(
                    "Security event persistence unavailable."
                )
        return response
