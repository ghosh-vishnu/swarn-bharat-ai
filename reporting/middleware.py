from django.db import transaction


class AdminAuditMiddleware:
    """Record successful administrative mutations without storing request bodies."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.path.startswith("/api/v1/admin/payment-orders/"):
            # Recovery performs a provider read followed by its own atomic audit/write.
            return self.get_response(request)
        if request.method not in {
            "POST",
            "PUT",
            "PATCH",
            "DELETE",
        } or not request.path.startswith("/api/v1/admin/"):
            return self.get_response(request)
        with transaction.atomic():
            response = self.get_response(request)
            if response.status_code >= 400:
                transaction.set_rollback(True)
            elif getattr(request, "user", None) and request.user.is_authenticated:
                from .models import AuditEvent

                AuditEvent.objects.create(
                    actor=request.user,
                    action="admin.api." + request.method.lower(),
                    object_type="api",
                    object_id=request.path[:100],
                    metadata={
                        "route": request.resolver_match.view_name
                        if request.resolver_match
                        else ""
                    },
                )
            return response
